"""Apply after net01/android/prepare.py --account-groups, only to an unused isolated runner."""
from pathlib import Path
import hashlib,sys,zipfile,shutil,re,os
w,apk,archive=map(lambda p:Path(p).resolve(strict=True),sys.argv[1:4])
assert w.parent==Path(os.environ['LOCALAPPDATA'])/'Temp' and re.fullmatch('Envelope-D5-[0-9]{6}',w.name)
android=w/'phone/android/app'
manifest=android/'src/main/AndroidManifest.xml'
java=android/'src/main/java/com/iamlouis/envelope/Net01.java'
dart=w/'phone/lib/net01.dart'
def edit(p,s,t):
    raw=p.read_text('utf8')
    assert raw.count(s)==1,(p,s)
    p.write_text(raw.replace(s,t),'utf8')
for p in [manifest,java,dart,android/'build.gradle.kts']:edit(p,'mdg05','mdf31')
edit(manifest,'<application','<queries><package android:name="com.iamlouis.envelope"/></queries>\n  <application')
tag='engine = new FlutterEngine(getTargetContext());'
edit(java,tag,'''final String source;
                try { source = getTargetContext().getPackageManager().getApplicationInfo("com.iamlouis.envelope",0).sourceDir;
                android.system.Os.setenv("ENVELOPE_RELEASE_APK",source,true);
                } catch (Exception e) { throw new IllegalStateException(e); }
                '''+tag)
edit(java,'case "dir":','''case "release":
                                try(java.util.zip.ZipFile file = new java.util.zip.ZipFile(source);
                                    java.io.InputStream in = file.getInputStream(file.getEntry("assets/flutter_assets/assets/relay/ha-bootstrap.json"));
                                    java.util.Scanner reader = new java.util.Scanner(in,"UTF-8")) {
                                    reply.success(reader.useDelimiter("\\\\A").next());
                                }
                                break;
                            case "dir":''')
edit(w/'phone/lib/envelope_native.dart',"DynamicLibrary.open('libenvelope_ffi.so')",
    """DynamicLibrary.open("${Platform.environment['ENVELOPE_RELEASE_APK']!}!/lib/arm64-v8a/libenvelope_ffi.so")""")
tag="if(cfg['fixture']==true){"
edit(dart,tag,tag+"""
          final trust=jsonDecode((await channel.invokeMethod<String>('release'))!);
          final check=AndroidRelayHaClient(adminPublic:trust['admin_public'],clusterId:trust['cluster_id'],
            bootstrapUrls:(trust['bootstrap_urls'] as List).cast<String>().map((s)=>s+'/').toList(),
            native:native.haV2,store:db.relayHa);
          try {
            final signed=await check.discover();
            emit({'production':true,'node':signed['node_id'],'term':signed['leader_term'],'ready':signed['ready'],'capabilities':signed['capabilities']});
          }catch(e){emit({'production':false,'type':e.runtimeType.toString(),'code':e is RelayHaException?e.code:null});}
          finally{check.close();}
""")
folder=w/'portable'
folder.mkdir()
with zipfile.ZipFile(archive) as z,zipfile.ZipFile(apk) as arm:
    assert z.read('envelope-ha.json')==arm.read('assets/flutter_assets/assets/relay/ha-bootstrap.json')
    for n in ['Envelope.Windows.dll','Envelope.Windows.Core.dll','QRCoder.dll','zxing.dll','envelope_ffi.dll']:
        z.extract(n,folder)
    assert arm.getinfo('lib/arm64-v8a/libenvelope_ffi.so').compress_type==0
    print('apk native',hashlib.sha256(arm.read('lib/arm64-v8a/libenvelope_ffi.so')).hexdigest())
p=w/'guard-runner/Net01.csproj'
edit(p,re.search('<ProjectReference [^>]+>',p.read_text('utf8'))[0],
     '\n'.join(f'<Reference Include="{v.stem}"><HintPath>{v}</HintPath></Reference>' for v in folder.glob('*.dll') if v.name!='envelope_ffi.dll'))


