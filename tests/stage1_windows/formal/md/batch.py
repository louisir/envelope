"""Rerun paired device, archive and group checks on a single release worker set."""
from pathlib import Path
import sys
here=Path(__file__).resolve().parent
stage=here.parents[1]
sys.path.insert(0,str(stage/'history'))
from account_groups import GroupHistoryBatch
from history import s,HistoryBatch
s.APP=s.live.APP=s.mixed.APP='com.iamlouis.envelope.mdf31'
s.mixed.COMPONENT=s.APP+'/com.iamlouis.envelope.Net01'
if __name__=='__main__':
    scenario=sys.argv.pop(1)
    cls={'sync':s.SyncBatch,'history':HistoryBatch,'groups':GroupHistoryBatch}[scenario]
    s.main(cls,[*here.glob('*.py'),*(stage/'history').glob('*.py'),*(stage/'history').glob('*.cs'),
        *(stage/'history').glob('*.dart'),stage/'files/storage.dart',stage/'net01/Net01.csproj',
        *[s.run.ROOT/'apps/envelope_app/lib'/n for n in ('android_relay_ha_client.dart','android_multi_device.dart','main.dart')],
        s.run.ROOT/'apps/envelope_windows/Envelope.Windows.Core/Networking/EnvelopeHaServerClient.cs'])

