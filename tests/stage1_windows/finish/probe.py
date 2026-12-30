"""Preflight an in-place upgrade of only the dedicated lab APK. No business calls."""
from rounds import s, Batch, HERE, Path, sys, require
work=Path(sys.argv[1]).resolve(strict=True)
out=Path(sys.argv[2]).resolve()
old=s.lab.read(out.parent.parent/'freeze.json')
require('--probe' in sys.argv and '--vm' in sys.argv and '--previous' in sys.argv and
        sys.argv[sys.argv.index('--previous')+1]==old['apk'],'previous APK')
files,relay,etcd=s.bundle(work,release_relay=True)
require(files==old['files'] and s.sha(relay)==old['relay'] and s.sha(etcd)==old['etcd'],'binaries')
sources=[s.run.ROOT/k for k in old['source']]
require(all(s.sha(s.run.ROOT/k)==v for k,v in old['source'].items()),'old source')
s.main(Batch,sources+[HERE/'prepare.py',HERE/'probe.py',HERE/'checks.py',
                     HERE/'backup_review.py',s.run.ROOT/'apps/envelope_app/lib/android_multi_device_outbox.dart'],
       security=True)

