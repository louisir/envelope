"""Build isolated input-validation instrumentation without changing a product source."""
from pathlib import Path
import os,sys,shutil
from xml.sax.saxutils import escape

HERE=Path(__file__).resolve().parent
WORK=Path(sys.argv[1]).resolve(strict=True)
if not WORK.is_relative_to(Path(os.environ['LOCALAPPDATA'])/'Temp') or not WORK.name.startswith('Envelope-D7-'):
    raise ValueError('lab only')
runner=WORK/'guard-runner'
runner.mkdir()
src=HERE.parent/'net01'
for name in ('Program.cs','Multiple.cs'):
    shutil.copyfile(src/name,runner/name)
proj=(src/'Net01.csproj').read_text('utf8')
for ref in ('../groups/Groups.cs','../files/Files.cs','../history/History.cs',
            '../../../apps/envelope_windows/Envelope.Windows/Envelope.Windows.csproj'):
    proj=proj.replace(ref,escape(str((src/ref).resolve(strict=True))))
proj=proj.replace('    <Compile Include="../sync/Sync.cs" />','')
(runner/'Net01.csproj').write_text(proj,'utf8')


def change(text,old,new):
    if text.count(old)!=1:raise ValueError(old[:44])
    return text.replace(old,new)


cs=(HERE.parent/'sync/Sync.cs').read_text('utf8')
cs=change(cs,'            switch(action)',r'''            try
            {
            switch(action)''')
cs=change(cs,'                case "request":',r'''                case "preview":
                    reply["preview"]=engine.PreviewContactImport(q.GetProperty("contact").GetRawText()).KeyId;
                    break;
                case "mark":
                    await engine.SetContactHumanVerificationAsync(Arg("key"),true);
                    break;
                case "invalidWords":
                    var phrase=Enumerable.Repeat("abandon",24).ToArray();
                    switch(Arg("sample"))
                    {
                        case "short": phrase=phrase[..23];break;
                        case "word": phrase[0]="not-in-the-wordlist";break;
                        case "checksum": break;
                        default: throw new ArgumentException("unknown sample");
                    }
                    _=native.RecoverIdentity("Lab",
                        Envelope.Windows.Core.Models.RecoveryPhrase.Parse(string.Join(' ',phrase)));
                    break;
                case "request":''')
cs=change(cs,'q.GetProperty("request").GetRawText(),Arg("challenge")',
          'q.TryGetProperty("raw",out var raw)?raw.GetString()!:q.GetProperty("request").GetRawText(),Arg("challenge")')
cs=change(cs,'            if(action is "add" or "edit" or "delete" or "read")',r'''            }
            catch(Exception ex) when(q.TryGetProperty("reject",out var reject) && reject.GetBoolean() &&
                ex is EnvelopeNativeException or System.Security.Cryptography.CryptographicException
                or JsonException or InvalidDataException or FormatException or InvalidOperationException
                or SecureStoreException)
            {
                reply["denied"]=ex.GetType().Name;
            }
            if(!reply.ContainsKey("denied") && action is ("add" or "edit" or "delete" or "read"))''')
cs=change(cs,'            reply["contacts"]=s.Contacts.',r'''            reply["verified"]=s.Contacts.Where(x=>x.HumanVerified).Select(x=>x.KeyId).ToArray();
            reply["pending"]=s.PendingDeviceLink!=null;
            reply["contacts"]=s.Contacts.''')
(runner/'Sync.cs').write_text(cs,'utf8')

path=WORK/'phone/lib/sync.dart'
dart=path.read_text('utf8')
dart=change(dart,"      if(action=='root'||action=='request'){",r'''      try {
      if(action=='preview'){
        reply['preview']=native.parseContact(jsonEncode(q['contact'])).keyId;
      } else if(action=='invalidWords'){
        final words=List.filled(q['sample']=='short'?23:24,'abandon');
        if(q['sample']=='word')words[0]='not-in-the-wordlist';
        native.recoverIdentity(displayName:'Lab',recoveryPhrase:words.join(' '));
      } else if(action=='root'||action=='request'){''')
dart=change(dart,"        final request=multiDeviceMap(q['request']);",
            "        final request=multiDeviceMap(q.containsKey('raw')?jsonDecode(q['raw']):q['request']);")
dart=change(dart,'      final s=page._multiDeviceState;',r'''      } catch(e){
        if(q['reject']!=true || !(e is FormatException || e is EnvelopeNativeException ||
            e is AndroidMultiDeviceRejected || e is SecureStoreException))rethrow;
        reply['denied']=e.runtimeType.toString();
      }
      final s=page._multiDeviceState;
      reply['pending']=s!=null&&!s.isBound&&!s.isPrimary;''')
path.write_text(dart,'utf8')

