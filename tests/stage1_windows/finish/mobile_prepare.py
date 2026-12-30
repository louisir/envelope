"""Build the isolated profile. Route observed stores and lookups through the product HTTP reader."""
from pathlib import Path
import subprocess
import sys

here=Path(__file__).resolve().parent
work=Path(sys.argv[1]).resolve(strict=True)
subprocess.run([sys.executable,'-B',str(here/'store_prepare.py'),str(work)],check=True)
lib=work/'phone/lib'


def replace(name,pairs):
    p=lib/name
    source=p.read_text('utf8')
    for before,after in pairs:
        if source.count(before)!=1:raise ValueError((name,before))
        source=source.replace(before,after)
    p.write_text(source,'utf8')


# Keep the original host, URL, certificate pin and private bootstrap guards.
# Observing response headers avoids reading bodies the product intentionally cancels.
replace('android_relay_ha_client.dart',[
    ('  Future<Map<String, Object?>> _httpRequest(','''  Future<Map<String, Object?>> labRequest(
    HttpClient http, Uri base, String method, String path, Map<String,Object?>? body,
    void Function(int,String?) record,
  ) => _httpRequest(http,base,method,path,body,const Duration(seconds:60),
      16*1024*1024,false,record);

  Future<Map<String, Object?>> _httpRequest('''),
    ('    bool statusProbe,\n  ) async {','    bool statusProbe, [void Function(int,String?)? record]\n  ) async {'),
    ('      final response = await request.close();','''      final response = await request.close();
      record?.call(response.statusCode,response.headers.value(HttpHeaders.retryAfterHeader));''')])
replace('net01.dart',[
    ('    final request=await http.openUrl(method,uri);',"""    if(path=='v2/accounts/devices/lookup'||path=='v2/envelopes'){
      final client=await page._getAndroidRelayClient();
      return client.labRequest(http,base,method,path,body,(code,delay){
        emit({'http':uri.path,'status':code,'retry_header':delay,'target':destination});
      });
    }
    final request=await http.openUrl(method,uri);""")])
replace('android_secure_store.dart',[
    ('  static Uint8List read(String uri, int offset, int length) {',"""  static String? mutateUri;
  static String? mutation;
  static int applied=0;
  static Uint8List read(String uri, int offset, int length) {"""),
    ('    final bytes = local(uri).readAsBytesSync();',"""    final bytes = local(uri).readAsBytesSync();
    if(uri==mutateUri && offset==0 && bytes.length==8193){
      mutateUri=null;
      final changed=switch(mutation){
        'grow'=>[...bytes,77],
        'shrink'=>bytes.sublist(0,bytes.length-1),
        'rewrite'=>[bytes.first^1,...bytes.skip(1)],
        _=>throw StateError('sample'),
      };
      local(uri).writeAsBytesSync(changed,flush:true);
      applied++;
    }
    if(offset>=bytes.length)return Uint8List(0);""")])
replace('sync.dart',[("      if(action=='checkBudget'){","""      if(action=='mutateSeal'){
        final contact=(await db.getContact(q['key']))!;
        final before=await db.getSealedEnvelopes();
        final count=LabFiles.root.listSync().length;
        final source=LabFiles.create('source.bin','application/octet-stream',
          Uint8List.fromList(List.generate(8193,(i)=>i&255)));
        final prior=LabFiles.applied;
        LabFiles.mutateUri=source.uri;
        LabFiles.mutation=q['variant'] as String;
        try {
          final file=AndroidPickedFile(name:source.name,mime:source.mime,uri:source.uri,sizeBytes:8193);
          await page._createAndroidFileSealResultForPickedFile(contact,file);
          throw StateError('unexpected seal');
        } on SecureStoreException catch(e) {
          if(!e.toString().contains('密封源文件已变化'))rethrow;
          reply['refused']=true;
        } finally {
          LabFiles.mutateUri=null;
          LabFiles.remove(source.uri);
        }
        final after=await db.getSealedEnvelopes();
        reply['unchanged']=listEquals(before.map((v)=>v.envelopeId).toList(),after.map((v)=>v.envelopeId).toList());
        reply['applied']=LabFiles.applied-prior;
        reply['residual']=LabFiles.root.listSync().length-count;
      } else if(action=='checkBudget'){""")])

