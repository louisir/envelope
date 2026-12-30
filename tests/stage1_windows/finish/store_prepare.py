"""Build the D7 isolation harness with app-private SQLCipher migration and rollback probes."""
from pathlib import Path
import os
import subprocess
import sys

here=Path(__file__).resolve().parent
work=Path(sys.argv[1]).resolve(strict=True)
if work.parent!=Path(os.environ['LOCALAPPDATA'])/'Temp' or not work.name.startswith('Envelope-D7-'):
    raise ValueError('lab only')
subprocess.run([sys.executable,'-B',str(here/'receipt_prepare.py'),str(work)],check=True)
lib=work/'phone/lib'
path=lib/'android_db_store.dart'
db=path.read_text('utf8')
if db.count('  static late String labName;')!=1:raise ValueError('private store')
db="import 'dart:io' show File;\n"+db.replace('  static late String labName;',
     '  static late String labName;\n'+(here/'store_lab.dart').read_text('utf8'))
anchor='        report?.call(envelope, error, false);'
if db.count(anchor)!=1:raise ValueError('failure signal')
db=db.replace(anchor,"        if (error.toString().contains('lab_write_failure')) labAbortCount++;\n"+anchor)
path.write_text(db,'utf8')
path=work/'guard-runner/Sync.cs'
cs=path.read_text('utf8')
anchor='or SecureStoreException)'
if cs.count(anchor)!=1:raise ValueError('negative test')
cs=cs.replace(anchor,'or ArgumentException or SecureStoreException)')
anchor='engine.PreviewContactImport(q.GetProperty("contact").GetRawText()).KeyId'
if cs.count(anchor)!=1:raise ValueError('preview')
cs=cs.replace(anchor,'engine.PreviewContactImport(q.TryGetProperty("sampleText",out var inputText) ? inputText.GetString()! : q.GetProperty("contact").GetRawText()).KeyId')
anchor='                case "preview":'
if cs.count(anchor)!=1:raise ValueError('group budget')
cs=cs.replace(anchor,"""                case "checkBudget":
                    var accepted=new List<bool>();
                    foreach (var sample in q.GetProperty("samples").EnumerateArray()) {
                        try {
                            EnvelopeClientEngine.ValidateGroupFileOutboxBudget(sample[0].GetInt32(),
                                sample[1].GetInt64(),sample[2].GetInt32());
                            accepted.Add(true);
                        }
                        catch (InvalidOperationException ex) when (ex.Message.Contains("256 MiB")) {
                            accepted.Add(false);
                        }
                    }
                    reply["accepted"]=accepted;
                    break;
                case "preview":""")
path.write_text(cs,'utf8')
path=lib/'sync.dart'
sync=path.read_text('utf8')
anchor="      if(action=='preview'){"
if sync.count(anchor)!=1:raise ValueError('instrumentation')
sync=sync.replace(anchor,"""      if(action=='checkBudget'){
        final accepted=<bool>[];
        for(final sample in q['samples']){
          try {
            page._validateAndroidGroupFileOutboxBudget(recipientCount:sample[0],
              totalFileBytes:sample[1],chunkCount:sample[2]);
            accepted.add(true);
          } on SecureStoreException catch(e){
            if(!e.toString().contains('256 MiB'))rethrow;
            accepted.add(false);
          }
        }
        reply['accepted']=accepted;
      } else if(action=='migrate'){
        reply['migration']=await db.labMigration(q['old'] as int,databasePassword);
      } else if(action=='denyWrite'){
        final table=q['table'] as String;
        reply['before']=await db.labStats();
        final previous=db.labAbortCount;
        await db.labDenyInsert(table,true);
        try {
          reply['sync']=await page._pullMultiDeviceMailbox(automatic:true);
        } finally {
          await db.labDenyInsert(table,false);
        }
        reply['aborts']=db.labAbortCount-previous;
        reply['after']=await db.labStats();
        await history({...q,'op':'rows'},reply);
        reply['waiting']=[for(final item in await db.pendingMultiDeviceIncoming()) item['envelope_id']];
      } else if(action=='preview'){""")
anchor="native.parseContact(jsonEncode(q['contact'])).keyId"
if sync.count(anchor)!=1:raise ValueError('preview')
sync=sync.replace(anchor,"native.parseContact((q['sampleText'] as String?) ?? jsonEncode(q['contact'])).keyId")
path.write_text(sync,'utf8')

path=lib/'history.dart'
history=path.read_text('utf8')
for before,after in [
 ("AndroidPickedFile(name:f.name,mime:f.mime,uri:f.uri,sizeBytes:data.length)",
  "AndroidPickedFile(name:(q['sampleName'] as String?) ?? f.name,mime:f.mime,uri:f.uri,sizeBytes:data.length)"),
 ("if(m.attachmentUri!=null)'size':", """if(m.attachmentUri!=null)'fileId':hash(utf8.encode(m.attachmentUri!)),
        if(m.attachmentUri!=null)'size':""")]:
    if history.count(before)!=1:raise ValueError('Android name sample')
    history=history.replace(before,after)
path.write_text(history,'utf8')

runner=work/'guard-runner'
project=runner/'Net01.csproj'
source=here.parent/'history/History.cs'
cs=source.read_text('utf8')
for before,after in [
 ('var input=Temp(" 历史.bin");',"""var input=Temp(" 历史.bin");
            if(q.TryGetProperty("sampleName", out var sample)) {
                var name=sample.GetString();
                Check(name=="重复 中文 01.bin" || name==new string('a',160)+".bin","fixed sample");
                input=Path.Combine(Directory.CreateDirectory(Temp(".inputs")).FullName,name!);
            }"""),
 ('hash=m.AttachmentPath==null?', """fileId=m.AttachmentPath==null?null:Hash5(System.Text.Encoding.UTF8.GetBytes(m.AttachmentPath)),
        hash=m.AttachmentPath==null?""")]:
    if cs.count(before)!=1:raise ValueError('Windows name sample')
    cs=cs.replace(before,after)
(runner/'History.cs').write_text(cs,'utf8')
xml=project.read_text('utf8')
entry='    <Compile Include="'+str(source)+'" />'
if xml.count(entry)!=1:raise ValueError('project')
project.write_text(xml.replace(entry,''),'utf8')

