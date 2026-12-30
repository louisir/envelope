"""Build inputs for a lab-only APK in a new, isolated temp checkout."""
from pathlib import Path
import os
import shutil
import sys

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[3]
src=ROOT/'apps/envelope_app'
work=Path(sys.argv[1]).resolve(strict=True)
automatic=sys.argv[2:]==['--automatic']
security=sys.argv[2:]==['--security']
files=sys.argv[2:]==['--files']
account_groups=sys.argv[2:]==['--account-groups']
history=automatic or account_groups or sys.argv[2:]==['--history']
groups=files or sys.argv[2:]==['--groups']
backlog=sys.argv[2:]==['--backlog']
sync=security or history or backlog or sys.argv[2:]==['--sync']
if not work.is_relative_to(Path(os.environ['LOCALAPPDATA'])/'Temp') or not work.name.startswith('Envelope-D7-' if security or automatic else 'Envelope-D5-' if files or history else 'Envelope-D4-' if backlog else 'Envelope-D3-' if sync else 'Envelope-D2-' if groups else 'Envelope-D1-'):
    raise ValueError('use a fresh private work directory')
app=work/'phone'
app.mkdir()
for name in ['lib','assets','android']:
    shutil.copytree(src/name,app/name,ignore=shutil.ignore_patterns(
        '.gradle','.kotlin','build','signing','key.properties','*.jks','*.keystore','jniLibs','kotlin','java','test'))
for name in ['pubspec.yaml','pubspec.lock','analysis_options.yaml']:
    shutil.copyfile(src/name,app/name)
main=app/'android/app/src/main'
java=main/'java/com/iamlouis/envelope'
java.mkdir(parents=True)
shutil.copyfile(HERE/'Net01.java',java/'Net01.java')
(main/'AndroidManifest.xml').write_text("""<manifest xmlns:android="http://schemas.android.com/apk/res/android">
  <uses-permission android:name="android.permission.INTERNET"/>
  <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE"/>
  <application android:label="Envelope NET01" android:allowBackup="false" android:usesCleartextTraffic="false">
    <meta-data android:name="flutterEmbedding" android:value="2"/>
  </application>
  <instrumentation android:name="com.iamlouis.envelope.Net01"
     android:targetPackage="com.iamlouis.envelope.net01" android:functionalTest="true"/>
</manifest>""",encoding='utf8')

def edit(path, edits):
    path=app/path
    text=path.read_text(encoding='utf8')
    for old,new in edits:
        if text.count(old)!=1:
            raise ValueError('unrecognized source: '+old[:50])
        text=text.replace(old,new)
    path.write_text(text,encoding='utf8')

edit('android/app/build.gradle.kts',[
    ('else -> "com.iamlouis.envelope.lab"','else -> "com.iamlouis.envelope.net01"'),
    ('val labPackage = when {','check(labEnabled && selectedLabs == 0 && !hasReleaseSigningConfig)\nval labPackage = when {')])
edit('lib/main.dart',[
    ('runApp(const EnvelopeApp());','runApp(RepaintBoundary(key: _Net01.surface,child:const EnvelopeApp()));'),
    ("import 'dart:async';", """import 'dart:async';
import 'dart:ui' as netImage;
import 'package:flutter/rendering.dart' show RenderRepaintBoundary, RenderEditable;"""),
    ("part 'private_lab.dart';","part 'private_lab.dart';\npart 'net01.dart';\npart 'multi.dart';"),
    ('if (_privateLabEnabled) HttpOverrides.global = _PrivateLabHttp();',
     "if (!_privateLabEnabled || !Platform.isAndroid) throw StateError('lab only');"),
    ('    unawaited(_initializeDiagnosticLog(repoRoot));',"""    if (_privateLabEnabled) {
      _androidLocalLockChecked = true;
      WidgetsBinding.instance.addPostFrameCallback((_) => _Net01(this).run());
      return;
    }
    unawaited(_initializeDiagnosticLog(repoRoot));"""),
    ("? (_lab?.url ?? '')","? 'https://127.0.0.1:1/'"),
    ('    if (!_secureStore.isSupported) {\n      if (!mounted) return;\n      setState(() {\n        _secureIdentityReady = false;',
    """    if (_privateLabEnabled) {
      if (_secureIdentity == null) throw StateError('missing isolated identity');
      return;
    }
    if (!_secureStore.isSupported) {
      if (!mounted) return;
      setState(() {
        _secureIdentityReady = false;"""),
    ('    if (!_androidP2pCooldown.canAttempt(\n      recipientKeyId: recipientKeyId,',
     '    _Net01.stage(intent);\n    if (!_androidP2pCooldown.canAttempt(\n      recipientKeyId: recipientKeyId,'),
    ("    _lab?.queued(text, event, sealed);","    if (_privateLabEnabled) await _MultiProbe.staged(db,message.envelopeId);"),
    ('onBuildTile: _lab?.observeTile,','onBuildTile: _Net01.tile,'),
    ('    return _androidRelayClient ??= () async {',"""    if (_privateLabEnabled) return _androidRelayClient!;
    return _androidRelayClient ??= () async {""")])
edit('lib/android_db_store.dart',[
    ('  static final AndroidDbStore instance', '  static late String labName;\n  Future<List<Map<String,Object?>>> netRows(String table) => _getDb().query(table);\n  static final AndroidDbStore instance'),
    ("join(dbDir, 'envelope_chat_secure.db')","join(dbDir, 'net01-$labName.db')")])
edit('lib/android_p2p.dart',[
    ('class AndroidP2pTransport {',"""class AndroidP2pTransport {
  static late String labBind;
  static late String labPeer;
  static late bool Function(Uint8List,AndroidP2pAck) labDrop;"""),
    ('ServerSocket.bind(InternetAddress.anyIPv4, 0)','ServerSocket.bind(labBind, 0)'),
    ('final addrs = await _localIpv4Addresses();','final addrs = (await _localIpv4Addresses()).where((ip) => ip == labBind).toList(); if (addrs.length != 1) throw StateError("lab address changed");'),
    ('    final parsed = AndroidP2pTicket.parse(ticket);',"""    final parsed = AndroidP2pTicket.parse(ticket);
    if (parsed.addrs.single != labPeer || parsed.port < 1024) throw StateError('not the pinned peer');"""),
    ('  Future<void> _handleSocket(Socket socket) async {',"""  Future<void> _handleSocket(Socket socket) async {
    if (socket.remoteAddress.address != labPeer) { socket.destroy(); return; }"""),
    ('      final ack = await handler(payload);',"""      final ack = await handler(payload);
      if (labDrop(payload,ack)) return;""")])
shutil.copyfile(HERE/'net01.dart',app/'lib/net01.dart')
shutil.copyfile(HERE/'multi.dart',app/'lib/multi.dart')
jni=main/'jniLibs/arm64-v8a'
jni.mkdir(parents=True)
shutil.copyfile(work/'rust/aarch64-linux-android/release/libenvelope_ffi.so',jni/'libenvelope_ffi.so')
if sync:
    for path in [main/'AndroidManifest.xml',java/'Net01.java',app/'lib/net01.dart',app/'android/app/build.gradle.kts']:
        edit(path,[('com.iamlouis.envelope.net01','com.iamlouis.envelope.ab07' if automatic else 'com.iamlouis.envelope.sec07' if security else 'com.iamlouis.envelope.mdg05' if account_groups else 'com.iamlouis.envelope.his05' if history else 'com.iamlouis.envelope.syn03')])
    edit(java/'Net01.java',[('done.await(105,','done.await(1250,')])
    edit('lib/main.dart',[
        ("part 'net01.dart';","part 'net01.dart';\npart 'sync.dart';"),
        ("if (_privateLabEnabled) await _MultiProbe.staged(db,message.envelopeId);","_lab?.queued(text, event, sealed);"),
        ('''        await _secureStore.writeMultiDeviceState(saved.toJson());
        if (saved.isBound && _secureIdentity?.keyId != saved.deviceKeyId) {
          _secureIdentity = await _secureStore.writeIdentity(
            saved.deviceIdentityJson,
          );
        }''','''        await _SyncProbe.persist(this, saved);''')])
    edit('lib/net01.dart',[
        ('if(participant!=null){',"""if(op=='sync'){
      await runSync();
      relay.close();
      return;
    }
    if(participant!=null){"""),
        ('timer.elapsed.inSeconds<76','timer.elapsed.inSeconds<220')])
    # Use the same revoke implementation after the lab controller authorizes
    # this operation on a disposable, isolated test account.
    source=(app/'lib/main.dart').read_text(encoding='utf8').split('Future<void> _revokeMultiDevice(')[1]
    revoke=source[source.index('final current ='):source.index('await _multiDeviceClient.publish();')+len('await _multiDeviceClient.publish();')]
    probe=(HERE.parents[1]/'sync/sync.dart').read_text(encoding='utf8')
    (app/'lib/sync.dart').write_text(probe.replace('// REVOKE_BODY',revoke.replace('_multiDeviceClient','page._multiDeviceClient')),encoding='utf8')
    if security:
        probes=HERE.parents[1]/'security'
        edit('lib/net01.dart',[
            ('  late AndroidDbStore db;', '  late AndroidDbStore db;\n  late String d7Password;'),
            ("      await db.ensureOpen(() async=>secrets['password'] as String);",
             "      d7Password=secrets['password'] as String;\n      await db.ensureOpen(() async=>d7Password);")])
        edit('lib/android_db_store.dart',[
            ("import 'dart:async';","import 'dart:async';\nimport 'dart:io';"),
            ('class AndroidDbStore {','class AndroidDbStore {\n'+(probes/'database.dart').read_text('utf8'))])
        prefix="      } else if(action=='read'){"
        edit('lib/sync.dart',[(prefix,(probes/'phone.dart').read_text('utf8')+'\n'+prefix)])
        edit(java/'Net01.java',[('case "frames":',"""case "algorithm": {
                                KeyStore ks=KeyStore.getInstance("AndroidKeyStore");
                                ks.load(null);
                                SecretKey k=(SecretKey)ks.getKey("net01_private",null);
                                if(k.getEncoded()!=null) throw new IllegalStateException();
                                reply.success(ks.getType()+"/"+k.getAlgorithm()+"/GCM");
                                break;
                            }
                            case "frames":""")])
    if backlog:
        edit('lib/main.dart',[('if (!result.duplicate) await refresh.committed();',
            '''if (!result.duplicate) {
            _SyncProbe.committed();
            await refresh.committed();
          }''')])
        edit('lib/net01.dart',[('    return json;','''    if (op=='sync' && uri.path.endsWith('/pull')) {
      emit({'page_count':(json['items'] as List).length,'next_cursor':json['next_cursor']});
    }
    return json;''')])
if groups:
    for path in [main/'AndroidManifest.xml',java/'Net01.java',app/'lib/net01.dart',app/'android/app/build.gradle.kts']:
        edit(path,[('com.iamlouis.envelope.net01','com.iamlouis.envelope.fil05' if files else 'com.iamlouis.envelope.grp02')])
    edit(java/'Net01.java',[('done.await(105,','done.await(1250,')])
    edit('lib/main.dart',[("part 'net01.dart';","part 'net01.dart';\npart 'groups.dart';")])
    edit('lib/net01.dart',[
        ('if(participant!=null){',"""if(op=='groups'){
      await groups();
      relay.close();
      return;
    }
    if(participant!=null){"""),
        ('timer.elapsed.inSeconds<76','timer.elapsed.inSeconds<200')])
    edit('lib/android_secure_store.dart',[("    final Uint8List? value;\n    try {\n      value = await _channel.invokeMethod<Uint8List>('readPickedFileChunk', {",
        """    if (uri=='fixture:d2') {
      final data = Uint8List.fromList(List<int>.generate(4096,(i)=>i%251));
      return data.sublist(offset,offset+length);
    }
    final Uint8List? value;
    try {
      value = await _channel.invokeMethod<Uint8List>('readPickedFileChunk', {""")])
    shutil.copyfile(HERE.parents[1]/'groups/groups.dart',app/'lib/groups.dart')
if files or history:
    folder=HERE.parents[1]/'files'
    if history:
        edit('lib/main.dart',[("part 'sync.dart';","part 'sync.dart';\npart 'history.dart';")])
        edit('lib/sync.dart',[("recoveryPhrase:native.generateRecoveryPhrase()).identityJson:null",
            "recoveryPhrase:await historyWords(q)).identityJson:null"),
            ("_Net01.need(action=='state','command');","if(action!='state')await history(q,reply);")])
        shutil.copyfile(folder.parent/'history/history.dart',app/'lib/history.dart')
    else:
        edit('lib/main.dart',[("part 'groups.dart';","part 'groups.dart';\npart 'files.dart';")])
    edit('lib/net01.dart',[
        ('  late AndroidDbStore db;', '  late AndroidDbStore db;\n  late final String recovery, databasePassword;'),
        ("final user=member==null?", "final words=native.generateRecoveryPhrase();\n        final user=member==null?"),
        ('recoveryPhrase:native.generateRecoveryPhrase()).identityJson:','recoveryPhrase:words).identityJson:'),
        ("{'password':password,'identity':user", "{'words':words,'password':password,'identity':user"),
        ("final identity=secrets['identity']", """recovery=secrets['words'];
      databasePassword=secrets['password'];
      LabFiles.root=Directory('$path/$name.data')..createSync();
      final identity=secrets['identity']""")])
    if files:
        edit('lib/groups.dart',[("default:throw StateError('unsupported group probe');",
            "default:await files(q,response,targets);")])
        shutil.copyfile(folder/'files.dart',app/'lib/files.dart')
    # The isolated package has no document picker, shared storage or production
    # platform channel. Substitute only its byte I/O, preserving client methods.
    io=app/'lib/android_secure_store.dart'
    text=io.read_text(encoding='utf8')
    for method,body in {
        'readPickedFileChunk':'return LabFiles.read(uri,offset,length);',
        'createSavedFile':'return LabFiles.create(name,mime);',
        'saveReceivedFile':'return LabFiles.create(name,mime,bytes);',
        'appendSavedFileBytes':'LabFiles.local(uri).writeAsBytesSync(bytes,mode:FileMode.append,flush:true);',
        'finishSavedFile':'return LabFiles.finish(file,bytes);',
        'deleteSavedFile':'return LabFiles.remove(uri);',
        'pruneSavedFiles':'return LabFiles.prune(prefix,keep,preserve);' if automatic else 'return 0;',
        **({'writeAutoBackupLastAtUnixMs':'LabFiles.lastBackup=lastBackupAtUnixMs;'} if automatic else {}),
    }.items():
        if text.count(' '+method+'(')!=1:raise ValueError(method)
        start=text.index(' async {',text.index(' '+method+'('))+8
        end=text.index('\n  }',start)
        text=text[:start]+'\n    '+body+text[end:]
    io.write_text(text+'\n'+(folder/'storage.dart').read_text(encoding='utf8'),encoding='utf8')
if automatic:
    folder=HERE.parents[1]/'automatic'
    marker="      final result=await page._exportDeviceHistory();\n      r['wire']=base64.encode(LabFiles.local(result.uri).readAsBytesSync());"
    edit('lib/history.dart',[(marker,(folder/'auto.dart').read_text('utf8'))])
    edit('lib/android_secure_store.dart',[('  static int _serial = 0;', (folder/'lab.dart').read_text('utf8')+'\n  static int _serial = 0;'),
        ('    final f = File(\'${root.path}/${DateTime.now().microsecondsSinceEpoch}-${_serial++}.bin\')',
         '    final f = File(name.startsWith("account-auto-") ? "${root.path}/$name" : "${root.path}/${DateTime.now().microsecondsSinceEpoch}-${_serial++}.bin")')])
print('prepared isolated instrumentation project')
