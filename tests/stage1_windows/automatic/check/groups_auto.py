"""Exercise the existing six-group matrix with scheduled archives on every device."""
from pathlib import Path
import os
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from auto import s, write_new, require
from account_groups import GroupHistoryBatch

s.APP=s.live.APP=s.mixed.APP='com.iamlouis.envelope.ab07'
s.mixed.COMPONENT=s.APP+'/com.iamlouis.envelope.Net01'


class ScheduledGroups(GroupHistoryBatch):
    def call(self,d,op,**kwargs):
        if op=='archive':
            kwargs['automatic']=True
        r=super().call(d,op,**kwargs)
        if op=='archive':
            require(r['auto'] and r['retained']==1,'archive rotation')
        return r


def manifest(path,data):
    if path.name=='candidate.json':
        root=s.run.ROOT
        files=[HERE/'groups_auto.py', HERE/'groups_review.py',
               HERE.parents[1]/'history/check/check_groups.py',
               root/'apps/envelope_app/lib/device_groups.dart',
               root/'crates/envelope-core/src/multidevice/groups.rs',
               root/'crates/envelope-core/src/multidevice.rs']
        files.extend(root/'apps/envelope_windows/Envelope.Windows.Core/Application'/('EnvelopeClientEngine.'+n+'.cs')
                     for n in ('Groups','DeviceGroups','OfflineGroups'))
        data=dict(data,extra={str(p.relative_to(root)):s.sha(p) for p in files})
    write_new(path,data)


if __name__=='__main__':
    frozen=s.lab.read(Path(sys.argv[2]).resolve().parent/'freeze.json')
    sources=[s.run.ROOT/p for p in frozen['source']]
    require(all(p.is_file() and p.resolve().is_relative_to(s.run.ROOT) and
                s.sha(p)==frozen['source'][str(p.relative_to(s.run.ROOT))] for p in sources),'source changed')
    s.write_new=manifest
    os.environ.pop('ENVELOPE_D7_TEST',None)
    s.main(ScheduledGroups,sources,security=True)
