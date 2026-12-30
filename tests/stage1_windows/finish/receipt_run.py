"""Validate the precise P0 delta before launching isolated lab clients."""
import os
from guard_round import Batch, Path, sys, s, HERE, write_new, require

CHANGES={Path(x) for x in (
    'apps/envelope_windows/Envelope.Windows.Core/Application/EnvelopeClientEngine.DeviceFiles.cs',
    'apps/envelope_app/lib/android_db_store.dart',
    'apps/envelope_app/lib/android_relay_ha_store.dart',
    'apps/envelope_windows/Envelope.Windows.Core/Application/EnvelopeClientEngine.Ha.cs',
)}


def run(fn):
    work=Path(sys.argv[1]).resolve(strict=True)
    out=Path(sys.argv[2]).resolve()
    root=s.run.ROOT
    base=root/'artifacts/acceptance/P0-20261230-0403'
    old=s.lab.read(base/'freeze.json')
    files,relay,etcd=s.bundle(work,release_relay=True)
    source=root/'apps/envelope-server/tests/support/tcp_interop.rs'
    require(out.parent==base/'v9' and files.keys()==old['files'].keys() and
            {k for k,v in files.items() if v!=old['files'][k]}==
            {'Envelope.Windows.Acceptance.dll','Envelope.Windows.Core.dll','Envelope.Windows.dll'} and
            s.sha(etcd)==old['etcd'] and s.sha(relay)!=old['relay'] and
            s.sha(source)==s.sha(work/'src'/source.relative_to(root)),'host')
    if '--probe' in sys.argv:
        require('--previous' in sys.argv and sys.argv[sys.argv.index('--previous')+1]==old['apk'],'previous')
    require({Path(k) for k,v in old['source'].items() if s.sha(root/k)!=v}==CHANGES and
            all(s.sha(base/'before-v9'/k)==old['source'][str(k)] for k in CHANGES),'unexpected delta')
    sources=[root/k for k in old['source']]+[HERE/'receipt_prepare.py',HERE/'receipt_run.py',
             root/'apps/envelope_app/lib/device_groups.dart',source,HERE/'guarded_review.py',HERE/'group_round.py']
    def manifest(path,data):
        if path.name=='candidate.json':
            inputs=[work/'guard-runner/Sync.cs',work/'phone/lib/sync.dart']
            scripts=[HERE/(fn.__name__+'.py'),HERE/(fn.__name__+'_review.py'),HERE/'review.py',HERE.parent/'sync/check/verify.py']
            data=dict(data,scenario=fn.__name__,generated={p.name:s.sha(p) for p in inputs},
                      extra={str(p.relative_to(root)):s.sha(p) for p in scripts})
        write_new(path,data)
    class Run(Batch):
        def scenario(self):fn(self)
    s.write_new=manifest
    if fn.__name__=='unknown':os.environ['ENVELOPE_UNKNOWN_FIRST_FOUR']='1'
    else:os.environ.pop('ENVELOPE_UNKNOWN_FIRST_FOUR',None)
    s.main(Run,sources,security=True)
