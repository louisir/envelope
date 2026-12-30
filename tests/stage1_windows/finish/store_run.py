"""Pin the v9 baseline, generated instrumentation and v10 executable inputs."""
import os
import rounds
from guard_round import Batch, Path, sys, s, HERE, write_new, require
from capacity_clean import ManagedWorker


def run(fn):
    work=Path(sys.argv[1]).resolve(strict=True)
    out=Path(sys.argv[2]).resolve()
    root=s.run.ROOT
    base=root/'artifacts/acceptance/Continue-20261230-0838'
    prior=base.parent/'P0-20261230-0403/v9/freeze.json'
    old=s.lab.read(prior)
    require(out.parent==base/'v10' and not out.exists(),'new evidence only')
    files,relay,etcd=s.bundle(work,release_relay=True)
    require(files.keys()==old['files'].keys() and
            {k for k,v in files.items() if v!=old['files'][k]}==
            {'Envelope.Windows.Acceptance.dll','Envelope.Windows.Core.dll','Envelope.Windows.dll'} and
            files['Envelope.Windows.Core.dll']==s.sha(work/'testsbin/Envelope.Windows.Core.dll') and
            s.sha(etcd)==old['etcd'] and s.sha(relay)==old['relay'],'host')
    if '--probe' in sys.argv:
        require('--previous' in sys.argv and sys.argv[sys.argv.index('--previous')+1]==old['apk'],'previous')
    changed={Path(k) for k,v in old['source'].items() if s.sha(root/k)!=v}
    require(changed=={Path('apps/envelope_app/lib/main.dart')} and
            all(s.sha(base/'before-v10'/k)==old['source'][str(k)] for k in changed),'delta')
    sources=[root/k for k in old['source']]+[
        HERE/n for n in ('store_prepare.py','store_lab.dart','store_run.py','capacity_clean.py','switchtrust.py')]+[
        root/'apps/envelope_app/lib/app_localizations.dart',
        root/'apps/envelope_app/lib/attachment_name.dart',
        root/'apps/envelope_app/lib/legacy_envelope_reader.dart',
        root/'apps/envelope_app/assets/manual/android-user-manual.html',
        root/'apps/envelope_windows/Envelope.Windows/Resources/Strings.zh-CN.xaml',
        root/'apps/envelope_windows/Envelope.Windows/Resources/Strings.en-US.xaml']
    def manifest(path,data):
        if path.name=='candidate.json':
            inputs=[work/'guard-runner/History.cs',work/'phone/lib/history.dart',work/'guard-runner/Sync.cs',work/'phone/lib/sync.dart',
                    work/'phone/lib/android_db_store.dart',work/'phone/lib/main.dart']
            scripts=[HERE/(fn.__name__+'.py'),HERE/(fn.__name__+'_review.py'),HERE/'review.py',
                     HERE.parent/'sync/check/verify.py',HERE.parent/'history/account_groups.py',
                     HERE.parent/'history/history.py']
            data=dict(data,scenario=fn.__name__,generated={p.name:s.sha(p) for p in inputs},
                      extra={str(p.relative_to(root)):s.sha(p) for p in scripts})
            if '--vm' in sys.argv and '--probe' not in sys.argv:
                require(data['generated']==s.lab.read(out.parent/'preflight2/candidate.json')['generated'],'probe inputs')
        write_new(path,data)
    class Run(Batch):
        def scenario(self):fn(self)
    s.write_new=manifest
    os.environ.pop('ENVELOPE_UNKNOWN_FIRST_FOUR',None)
    rounds.Worker=ManagedWorker
    s.main(Run,sources,security=True)

