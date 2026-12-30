"""Generate isolated instrumentation. Expose pending IDs, never the ciphertext."""
import sys, subprocess
from pathlib import Path

here=Path(__file__).resolve().parent
work=Path(sys.argv[1]).resolve(strict=True)
for script in ('prepare','guard_prepare'):
    subprocess.run([sys.executable,'-B',str(here/(script+'.py')),str(work)],check=True)
for p,old,new in [
    (work/'guard-runner/Sync.cs',
     'Check(s.MailboxQuarantine.Count==0 && s.DeferredMailboxEnvelopes.Count==0,"quarantined");',
     '''var gap=q.TryGetProperty("gap",out var show) && show.GetBoolean();
            Check(s.MailboxQuarantine.Count==0 && s.DeferredMailboxEnvelopes.Count==(gap?1:0),"quarantined");
            if(gap) reply["queued"]=s.DeferredMailboxEnvelopes.Where(x=>x.EnvelopeBase64.Length>0).Select(x=>x.EnvelopeId);'''),
    (work/'phone/lib/sync.dart',"      final rows=await db.netSummary('relay_ha_outbox');",
     """      if(q['gap']==true){
        reply['queued']=[for(final item in await db.pendingMultiDeviceIncoming())
          if((item['envelope_b64'] as String).isNotEmpty)item['envelope_id']];
      }
      final rows=await db.netSummary('relay_ha_outbox');""")]:
    text=p.read_text('utf8')
    if text.count(old)!=1:raise ValueError(p.name)
    p.write_text(text.replace(old,new),'utf8')
