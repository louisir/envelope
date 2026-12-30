"""Run a frozen private candidate under the shared D7 device guards."""
import os
import rounds
from capacity_clean import ManagedWorker
from guard_round import Batch, HERE, Path, sys, s, write_new, require


def main(scenario):
    work=Path(os.environ['LOCALAPPDATA'])/'Temp/Envelope-D7-301705'
    observer=Path(sys.argv[1]).resolve(strict=True)
    require(observer==work.parent/'Envelope-D7-301721','observer directory')
    out=Path(sys.argv[2]).resolve()
    base=s.run.ROOT/'artifacts/acceptance/Continue-20261230-0838'
    parent=base.parent/'Recovery-20261230-1657'
    old=s.lab.read(parent/'freeze.json')
    candidate=work/'candidate'
    manifest=s.lab.read(parent/'retry/inputs.json')
    files,previous,etcd=s.bundle(work,release_relay=True)
    relay,=(work/'cap').glob('ha_runtime-*.exe')
    require(out.parent==parent/'retry/observe2' and not out.exists() and
            files==manifest['files'] and s.sha(relay)==old['relay'] and
            s.sha(previous)==s.lab.read(base/'v10/freeze.json')['relay'] and
            s.sha(etcd)==old['etcd'],'bundle')
    require('--probe' not in sys.argv and '--previous' not in sys.argv,'reuse verified installation only')
    for path,original in old['source'].items():
        digest=manifest['patch'].get(Path(path).as_posix(),original)
        require(s.sha(s.run.ROOT/path)==digest,'source '+path)
        if Path(path).as_posix() in manifest['patch']:
            require(s.sha(candidate/path)==digest,'build source')
    require(s.sha(work/'phone/build/app/outputs/flutter-apk/app-profile.apk')==manifest['apk'],'apk')
    obs=s.lab.read(out.parent/'observer.json')
    require(all(s.sha(observer/'guard-runner'/n)==h for n,h in obs.items()),'observer inputs')
    expected=s.lab.read(parent/'retry/freeze.json')
    current=s.lab.read(out.parent/'freeze.json')
    dll='Envelope.Windows.Acceptance.dll'
    require(current==dict(expected,files={**files,dll:s.sha(observer/'win/worker'/dll)}),'only instrumentation')
    files=current['files']
    def record(p,data):
        if p.name=='candidate.json':
            generated={q.name:s.sha(q) for q in [
                work/'guard-runner/History.cs',work/'guard-runner/Sync.cs',
                *(work/'phone/lib'/n for n in ['history.dart','sync.dart','android_db_store.dart','main.dart',
                    'android_secure_store.dart','android_relay_ha_client.dart','net01.dart'])]}
            prior=s.lab.read(parent/'retry/preflight2/candidate.json')['generated']
            require(generated==prior,'instrumentation')
            generated['Sync.cs']=obs['Sync.cs']
            if data['vm']:
                require(data['frozen']['apk']!=old['apk'],'mobile change')
                profile=s.lab.read(s.lab.PROFILE)
                data['platforms']={}
                for label in s.live.PHONES:
                    info=s.live.guard_phone(profile,label,180)
                    data['platforms'][label]={k:info[k] for k in ('manufacturer','model','android','api')}
            extra=[HERE/q for q in ('reconnect_group.py','reconnect_group_review.py','review.py','group_round.py','../history/account_groups.py','guarded_review.py',
                'rounds.py','guard_round.py','capacity_clean.py','capacity_pages.py','../sync/check/verify.py')]
            data=dict(data,scenario='reconnect_group',generated=generated,extra={
                str(q.resolve().relative_to(s.run.ROOT)):s.sha(q) for q in extra})
        write_new(p,data)
    s.bundle=lambda *args,**kwargs:(files,relay,etcd)
    s.write_new=record
    rounds.Worker=ManagedWorker
    os.environ.pop('ENVELOPE_UNKNOWN_FIRST_FOUR',None)
    os.environ['ENVELOPE_D4_BACKLOG']='120'
    execute=scenario
    class Run(Batch):
        def scenario(self):
            execute(self)
    s.main(Run,[s.run.ROOT/k for k in old['source']]+[HERE/'resilience_fixed.py',
        HERE/'resilience.py',HERE/'resilience_review.py'],security=True)
