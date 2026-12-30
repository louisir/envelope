"""Modify private, headless instrumentation only. Run after stream/prepare.py."""
from pathlib import Path
import sys,os
here=Path(__file__).resolve().parent
work=Path(sys.argv[1]).resolve(strict=True)
assert work.is_relative_to(Path(os.environ['LOCALAPPDATA'])/'Temp') and work.name.startswith('Envelope-D5-')
def edit(rel,old,new):
    f=work/rel
    data=f.read_text('utf8')
    if data.count(old)!=1:raise ValueError((rel,old))
    f.write_text(data.replace(old,new),'utf8')

for path in ['android/app/src/main/AndroidManifest.xml','android/app/src/main/java/com/iamlouis/envelope/Net01.java','lib/net01.dart','android/app/build.gradle.kts']:
    edit('phone/'+path,'com.iamlouis.envelope.fil05','com.iamlouis.envelope.edge21')
net='phone/lib/net01.dart'
edit(net,"'staged':AndroidRelayHaAdapter.binding(row)","'staged':AndroidRelayHaAdapter.binding(row),'cipher':row['envelope_b64']")
edit(net,'      final identity=secrets',"""      page._diagnosticLog=DiagnosticLogService(directory:Directory('$path/$name.logs'));
      await page._diagnosticLog!.initialize();
      final identity=secrets""")
marker="    if (op=='send5'||op=='seal5') {"
edit('phone/lib/files.dart',marker,(here/'phone.inc').read_text('utf8')+'\n'+marker)
edit('phone/lib/files.dart',"        final result=await page._importAndroidOfflineStreamEnvelopeFile(f);","""        if(q['full']==true){
          await page._importAndroidOfflineEnvelopeFileCore(f);
          r['outcome']='accepted';
          r['id']=(await db.getMessages()).singleWhere((m)=>!before.any((z)=>z['id']==m.envelopeId)).envelopeId;
        } else {
        final result=await page._importAndroidOfflineStreamEnvelopeFile(f);""")
edit('phone/lib/files.dart',"        r['id']=result.message.envelopeId;","        r['id']=result.message.envelopeId;\n        }")
edit('guard-runner/Program.cs','logical=p.LogicalMessageId, beforeNetwork=true','logical=p.LogicalMessageId, cipher=p.EnvelopeBase64, beforeNetwork=true')
marker='        var before=JsonSerializer.Serialize(Rows5(engine.State,root));'
edit('guard-runner/Files.cs',marker,(here/'desktop.inc').read_text('utf8')+'\n'+marker)

