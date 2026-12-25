"""Build inputs for a lab-only APK in a new, isolated temp checkout."""
from pathlib import Path
import os
import shutil
import sys

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[3]
src=ROOT/'apps/envelope_app'
work=Path(sys.argv[1]).resolve(strict=True)
if not work.is_relative_to(Path(os.environ['LOCALAPPDATA'])/'Temp') or not work.name.startswith('Envelope-D1-'):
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
print('prepared isolated instrumentation project')
