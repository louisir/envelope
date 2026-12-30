"""Keep the v6 product DLLs, change only the Windows test host's startup lifetime."""
from rounds import s, Batch, HERE, Path, sys, require


def main():
    work=Path(sys.argv[1]).resolve(strict=True)
    out=Path(sys.argv[2]).resolve()
    prev=out.parent.parent/'v6'
    old=s.lab.read(prev/'freeze.json')
    apk=work/'phone/build/app/outputs/flutter-apk/app-profile.apk'
    require('--probe' in sys.argv and '--vm' in sys.argv and '--previous' in sys.argv and
            sys.argv[sys.argv.index('--previous')+1]==old['apk']==s.sha(apk),'previous APK')
    files,relay,etcd=s.bundle(work,release_relay=True)
    changed={name for name in files if files[name]!=old['files'].get(name)}
    require(files.keys()==old['files'].keys() and changed=={'Envelope.Windows.Acceptance.dll'} and
            s.sha(relay)==old['relay'] and s.sha(etcd)==old['etcd'],'binary mismatch')
    sources=[s.run.ROOT/k for k in old['source']]
    workers={HERE.parent/'net01/Program.cs',HERE.parent/'sync/Sync.cs'}
    require(workers.issubset(sources),'worker sources')
    for k,v in old['source'].items():
        file=s.run.ROOT/k
        if file in workers:
            require(s.sha(prev/'before-worker'/file.name)==v and s.sha(file)!=v,'worker snapshot')
        else:
            require(s.sha(file)==v,'old source')
    s.main(Batch,sources+[HERE/'worker_probe.py'],security=True)


if __name__=='__main__':
    main()
