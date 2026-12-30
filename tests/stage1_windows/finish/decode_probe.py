"""Check the Windows ciphertext reader change before reusing the same lab Android package."""
from rounds import s, Batch, HERE, Path, sys, require


def main():
    work=Path(sys.argv[1]).resolve(strict=True)
    out=Path(sys.argv[2]).resolve()
    prev=out.parent.parent/'v5'
    old=s.lab.read(prev/'freeze.json')
    apk=work/'phone/build/app/outputs/flutter-apk/app-profile.apk'
    require('--probe' in sys.argv and '--vm' in sys.argv and '--previous' in sys.argv and
            sys.argv[sys.argv.index('--previous')+1]==old['apk']==s.sha(apk),'previous APK')
    files,relay,etcd=s.bundle(work,release_relay=True)
    changed={name for name in files if files[name]!=old['files'].get(name)}
    require(files.keys()==old['files'].keys() and 'Envelope.Windows.Core.dll' in changed and
            changed<={'Envelope.Windows.Core.dll','Envelope.Windows.dll','Envelope.Windows.Acceptance.dll'} and
            s.sha(relay)==old['relay'] and s.sha(etcd)==old['etcd'],'binary mismatch')
    sources=[s.run.ROOT/k for k in old['source']]
    vault=s.run.ROOT/'apps/envelope_windows/Envelope.Windows.Core/Security/WindowsSecureStore.cs'
    require(vault in sources,'core source')
    for k,v in old['source'].items():
        file=s.run.ROOT/k
        if file==vault:
            require(s.sha(prev/'before-decode'/file.name)==v and s.sha(file)!=v,'vault snapshot')
        else:
            require(s.sha(file)==v,'old source')
    s.main(Batch,sources+[HERE/'decode_probe.py'],security=True)


if __name__=='__main__':
    main()
