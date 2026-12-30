"""Additional checks on outbound application buffers inside the disposable workers."""
from pathlib import Path
import os,sys
here=Path(__file__).resolve().parent
work=Path(sys.argv[1]).resolve(strict=True)
if not work.is_relative_to(Path(os.environ['LOCALAPPDATA'])/'Temp') or not work.name.startswith('Envelope-D5-'):
    raise ValueError('lab only')
def patch(rel,key,text):
    p=work/rel
    raw=p.read_text('utf8')
    if raw.count(key)!=1:raise ValueError(key)
    p.write_text(raw.replace(key,text),'utf8')

# No network recorder. Only pass/fail, hash and size leave the app process.
dart='phone/lib/net01.dart'
patch(dart,'  String step=',"""  List<int>? sample;
  String step=""")
patch(dart,"    if(body!=null) AndroidRelayHaClient.writeJsonBody(request,body);","""    if(path=='v2/envelopes'&&sample!=null){
      final bytes=base64Url.decode(base64Url.normalize(body!['body_b64'] as String));
      final obj=jsonDecode(utf8.decode(bytes));
      final cipher=base64Url.decode(base64Url.normalize(obj['envelope_b64'] as String));
      final token=sample!;
      final raw=latin1.decode(token);
      for(final part in [bytes,cipher]){
        final text=latin1.decode(part);
        need(!text.contains(raw)&&!text.contains(base64.encode(token).split('=').first)&&
             !text.contains(base64Url.encode(token).split('=').first),'outbound privacy');
      }
      emit({'outbound':true,'id':obj['binding']['envelope_id'],'size':cipher.length,
            'hash':crypto.sha256.convert(cipher).toString(),'hits':false});
    }
    if(body!=null) AndroidRelayHaClient.writeJsonBody(request,body);""")
patch(dart,"        step='send';","        step='send';sample=utf8.encode(cfg['text'] as String);")
patch('phone/lib/files.dart',"        final message=await page._saveOutgoingAndroidFile","        sample=bytes.sublist(0,48);\n        final message=await page._saveOutgoingAndroidFile")
patch('phone/lib/groups.dart',"      step=op;","      step=op;sample=op=='text'?utf8.encode(q['text'] as String):null;")
cs='guard-runner/Program.cs'
patch(cs,'    sealed class LabHttp',"""    static byte[]? sampleMarker;
    sealed class LabHttp""")
patch(cs,'            var text = Field("text");','            var text = Field("text");sampleMarker=Encoding.UTF8.GetBytes(text);')
patch(cs,'            var path=uri.AbsolutePath;',"""            var path=uri.AbsolutePath;
            if(path=="/v2/envelopes" && sampleMarker is { } sample) {
                static byte[] Decode(string value) {
                    value=value.Replace('-','+').Replace('_','/');
                    return Convert.FromBase64String(value.PadRight((value.Length+3)/4*4,'='));
                }
                using var document=JsonDocument.Parse(await request.Content!.ReadAsStringAsync(token));
                var bytes=Decode(document.RootElement.GetProperty("body_b64").GetString()!);
                using var stored=JsonDocument.Parse(bytes);
                var cipher=Decode(stored.RootElement.GetProperty("envelope_b64").GetString()!);
                var standard=Convert.ToBase64String(sample).TrimEnd('=');
                var url=standard.Replace('+','-').Replace('/','_');
                foreach(var part in new[]{bytes,cipher})
                    Check(!part.AsSpan().Contains(sample.AsSpan())&&!Encoding.Latin1.GetString(part).Contains(standard)
                        &&!Encoding.Latin1.GetString(part).Contains(url),"outbound privacy");
                Emit(new {outbound=true,id=stored.RootElement.GetProperty("binding").GetProperty("envelope_id").GetString(),
                    size=cipher.Length,hash=Hash5(cipher),hits=false});
            }""".replace('!part.AsSpan().Contains(sample.AsSpan())','part.AsSpan().IndexOf(sample)<0'))
patch('guard-runner/Files.cs','            r["source"]=Hash5(bytes);','            r["source"]=Hash5(bytes);sampleMarker=bytes[..48];')
src=(here.parent/'groups/Groups.cs').resolve(strict=True)
patch('guard-runner/Net01.csproj','    <Compile Include="'+str(src)+'" />','')
(work/'guard-runner/Groups.cs').write_bytes(src.read_bytes())
patch('guard-runner/Groups.cs','            var op = Arg("op");','            var op = Arg("op");sampleMarker=op=="text"?System.Text.Encoding.UTF8.GetBytes(Arg("text")):null;')

