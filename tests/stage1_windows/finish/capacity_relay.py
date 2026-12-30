"""Use the same clients and separately freeze the paginated test audit."""
import os
from capacity_pages import observe
from guard_round import Batch, Path, sys, s, HERE, write_new, require


def main(capacity):
    work=Path(sys.argv[1]).resolve(strict=True)
    out=Path(sys.argv[2]).resolve()
    base=s.run.ROOT/'artifacts/acceptance/P0-20261230-0403/v9'
    old=s.lab.read(base/'freeze.json')
    files,previous,etcd=s.bundle(work,release_relay=True)
    relay,=(work/'cap').glob('ha_runtime-*.exe')
    require(out.parent==base/'capacity' and files==old['files'] and s.sha(etcd)==old['etcd'] and
            s.sha(previous)==old['relay'] and s.sha(relay)!=old['relay'],'bundle')
    require(all(s.sha(s.run.ROOT/k)==v for k,v in old['source'].items()),'sources')
    if '--probe' in sys.argv:
        require('--previous' in sys.argv and sys.argv[sys.argv.index('--previous')+1]==old['apk'] and
                s.sha(work/'phone/build/app/outputs/flutter-apk/app-profile.apk')==old['apk'],'APK')
    serve=s.run.serve
    def start(batch,binary,exe,folder,cases):
        require(binary==relay and folder.parent==work,'private relay')
        batch.labdir=folder
        return serve(batch,binary,exe,folder,cases)
    def manifest(p,data):
        if p.name=='candidate.json':
            generated={q.name:s.sha(q) for q in (work/'guard-runner/Sync.cs',work/'phone/lib/sync.dart')}
            require(generated==s.lab.read(base/'preflight2/candidate.json')['generated'],'instrumentation')
            data=dict(data,scenario='capacity',generated=generated,extra={str(q.relative_to(s.run.ROOT)):s.sha(q)
                for q in [HERE/'capacity.py',HERE/'capacity_review.py',HERE/'review.py',HERE.parent/'sync/check/verify.py']})
        write_new(p,data)
    s.bundle=lambda *args,**kwargs:(files,relay,etcd)
    s.run.serve=start
    s.write_new=manifest
    os.environ.pop('ENVELOPE_UNKNOWN_FIRST_FOUR',None)
    class Run(Batch):
        def scenario(self):
            observe(self)
            capacity(self)
    s.main(Run,[s.run.ROOT/k for k in old['source']]+[HERE/'capacity_prepare.py',HERE/'capacity_relay.py',HERE/'capacity_pages.py',
        s.run.ROOT/'apps/envelope-server/tests/ha_runtime.rs'],security=True)
