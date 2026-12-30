"""Check only the two Android store changes since the last large-file batch."""
from rounds import s, Batch, HERE, Path, sys, require
work=Path(sys.argv[1]).resolve(strict=True)
out=Path(sys.argv[2]).resolve()
prev=out.parent.parent/'v3'
old=s.lab.read(prev/'freeze.json')
require('--probe' in sys.argv and '--vm' in sys.argv and '--previous' in sys.argv and
        sys.argv[sys.argv.index('--previous')+1]==old['apk'],'previous APK')
files,relay,etcd=s.bundle(work,release_relay=True)
require(files==old['files'] and s.sha(relay)==old['relay'] and s.sha(etcd)==old['etcd'],'binary mismatch')
sources=[s.run.ROOT/k for k in old['source']]
for k,v in old['source'].items():
    file=s.run.ROOT/k
    if file.name in ('android_db_store.dart','android_relay_ha_store.dart'):
        require(s.sha(prev/'before-projection'/file.name)==v,'snapshot')
    else:
        require(s.sha(file)==v,'old source')
s.main(Batch,sources+[HERE/'projection_probe.py'],security=True)
