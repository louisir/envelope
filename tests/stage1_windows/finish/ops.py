"""Cold restart from two new business databases with the original isolated control quorum."""
import base64
import os
import time
from urllib.parse import urlparse
from guard_round import Batch, Path, sys, s, HERE, write_new, require, ROOTS, LABELS, uuid


def ops(b):
    b.start()
    with b.sessions('before'):
        for d in LABELS:b.talk(d)
        sent=b.call('U-A','text',key=b.key_for('V-W'),texts=[uuid.uuid4().hex])
        pending=b.capture('U-A',sent)
        require(all(v[1]=='replicated' and v[2]=='pending' for v in pending.values()),'in flight')
    folder=b.labdir
    (folder/'recover-now').touch(exist_ok=False)
    deadline=time.monotonic()+105
    while not (folder/'recovered.json').is_file():
        require(time.monotonic()<deadline and not (folder/'relay-done.json').exists(),'recovery timeout')
        if b.vm:s.live.assert_slot(280)
        time.sleep(.25)
    result=s.lab.read(folder/'recovered.json')
    endpoint=urlparse(result['s1_url'])
    require(endpoint.scheme=='http' and endpoint.hostname=='127.0.0.1' and endpoint.port>1024 and
            result['config']['cluster_id']==b.cluster and result['old_config_retired'],'recovered')
    for n,digest in enumerate(result['snapshots']):
        path=folder/('backup-'+str(n))/'snapshot.sqlite3'
        require(base64.urlsafe_b64encode(bytes.fromhex(s.sha(path))).decode().rstrip('=')==digest,'snapshot digest')
    write_new(b.out/'recovered.json',result)
    b.relay_port=endpoint.port
    b.local_url=result['s1_url']
    for t in LABELS:
        if t not in b.phones and not (b.vm and t=='V-W'):b.urls[t]=b.local_url
    with b.sessions('after'):
        for t in LABELS:
            require(len(b.call(t,'state')['messages'])==(5 if t=='U-A' else 4),'client changed')
        for t in LABELS:
            if t!='U-A':b.call(t,'pull')
        b.delivered('U-A',pending)
        for d in LABELS:
            b.exchange(d,'text',[t for t in LABELS if t!=d],key=b.key_for('V-W' if d[0]=='U' else 'U-A'),
                       texts=[uuid.uuid4().hex])
        for t in LABELS:require(len(b.call(t,'pull')['messages'])==9,'replay')
    b.finish()


def main():
    work=Path(sys.argv[1]).resolve(strict=True)
    out=Path(sys.argv[2]).resolve()
    base=s.run.ROOT/'artifacts/acceptance/P0-20261230-0403/v9'
    old=s.lab.read(base/'freeze.json')
    files,previous,etcd=s.bundle(work,release_relay=True)
    relay,=(work/'dr').glob('ha_runtime-*.exe')
    require(out.parent==base/'ops' and files==old['files'] and s.sha(etcd)==old['etcd'] and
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
            data=dict(data,scenario='ops',generated=generated,extra={str(q.relative_to(s.run.ROOT)):s.sha(q)
                for q in [HERE/'ops.py',HERE/'ops_review.py',HERE/'review.py',HERE.parent/'sync/check/verify.py']})
        write_new(p,data)
    s.bundle=lambda *args,**kwargs:(files,relay,etcd)
    s.run.serve=start
    s.write_new=manifest
    os.environ.pop('ENVELOPE_UNKNOWN_FIRST_FOUR',None)
    class Run(Batch):
        def scenario(self):ops(self)
    s.main(Run,[s.run.ROOT/k for k in old['source']]+[HERE/'ops_prepare.py',HERE/'ops_recovery.rs',
        s.run.ROOT/'apps/envelope-server/tests/ha_runtime.rs',s.run.ROOT/'apps/envelope-server/src/ha/recovery.rs'],security=True)


if __name__=='__main__':main()
