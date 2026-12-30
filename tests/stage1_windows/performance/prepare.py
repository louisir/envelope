"""Generate an isolated lab12 profile project. Keep production package and signing untouched."""
import os
from pathlib import Path
import shutil
import sys

work=Path(sys.argv[1]).resolve(strict=True)
if not work.is_relative_to(Path(os.environ['LOCALAPPDATA'])/'Temp') or not work.name.startswith('Envelope-D6-'):
    raise ValueError('isolated work directory required')
src=Path(__file__).resolve().parents[3]/'apps/envelope_app'
app=work/'phone'
app.mkdir()
for name in ['lib','assets','android']:
    shutil.copytree(src/name,app/name,ignore=shutil.ignore_patterns('.gradle','.kotlin','build','signing','key.properties',
                    '*.jks','*.keystore','jniLibs','java','test'))
for name in ['pubspec.yaml','pubspec.lock','analysis_options.yaml']:
    shutil.copyfile(src/name,app/name)
def edit(name,old,new):
    p=app/name
    s=p.read_text('utf8')
    if s.count(old)!=1:raise ValueError(name)
    p.write_text(s.replace(old,new),encoding='utf8')
number=sys.argv[2]
if number not in ('12','13','14','15','16'):raise ValueError('unallocated candidate')
old='com.iamlouis.envelope.lab'
for name in ('android/app/build.gradle.kts','lib/private_lab.dart','android/app/src/main/kotlin/com/iamlouis/envelope/MainActivity.kt'):
    marker=("'" if name.endswith('dart') else '"')
    edit(name,marker+old+marker,marker+old+number+marker)
edit('android/app/build.gradle.kts','val labPackage = when {','check(labEnabled && selectedLabs == 0 && !hasReleaseSigningConfig)\nval labPackage = when {')
edit('android/app/src/main/kotlin/com/iamlouis/envelope/MainActivity.kt','setShowWhenLocked(true)','setShowWhenLocked(true)\n                setTurnScreenOn(true)')
if number!='12':
    # Match Windows offscreen mode. N3 uses the private HA route only.
    # No route advertisement or synthetic "read" interaction from a lab display.
    edit('lib/main.dart','Future<void> _advertiseDeviceListener() async {',
         'Future<void> _advertiseDeviceListener() async {\n    if (_privateLabEnabled) return;')
    edit('lib/main.dart','void _markAndroidContactMessagesSeen(String keyId) {',
         'void _markAndroidContactMessagesSeen(String keyId) {\n    if (_privateLabEnabled) return;')
if number=='15':
    sweep=Path(__file__).with_name('sweep.dart').read_text('utf8')
    edit('lib/private_lab.dart','  Future<void> _poll() async {',sweep+'\n  Future<void> _poll() async {')
    edit('lib/private_lab.dart',"'clock' => _clock.probe(),","'clock' => _clock.probe(),\n        'sweep' => await _sweep(),")
    edit('lib/private_lab.dart','void stop() => _timer?.cancel();',
         'void stop() { _timer?.cancel(); historyViewport.dispose(); }')
    edit('lib/main.dart','                reverse: true,\n                padding: const EdgeInsets.fromLTRB(14, 12, 14, 18),',
         '                controller: _lab?.historyViewport,\n                reverse: true,\n                padding: const EdgeInsets.fromLTRB(14, 12, 14, 18),')
if number in ('14','16'):
    here=Path(__file__).resolve().parent
    edit('lib/android_db_store.dart','class AndroidDbStore {',
         'class AndroidDbStore {\n'+(here/'seed.dart').read_text('utf8'))
    edit('lib/private_lab.dart', "    _timer = Timer.periodic(const Duration(milliseconds: 70), (_) {", """
    if (await _file('measure10000').exists()) {
      await _renderReady(10000,50);
      _write('interactive.json', {'session':_clock.probe()['mono_session'],'rows':page._androidMessageCount});
      final relay = await page._getAndroidRelayClient();
      await relay.discover();
    }
    _timer = Timer.periodic(const Duration(milliseconds: 70), (_) {""")
    edit('lib/private_lab.dart','  Future<void> _poll() async {',
         (here/'bench.dart').read_text('utf8')+'\n  Future<void> _poll() async {')
    edit('lib/private_lab.dart',"'load' => await _load(args),",
         "'load' => await _load(args),\n        'bench' => await _bench(),")
    edit('lib/private_lab.dart','      page._openAndroidChat(record);',"""
      final fill = await _file('fill10000').exists();
      final measure = await _file('measure10000').exists();
      if (fill && measure) throw StateError('ambiguous phase');
      if (!measure) await (await page._ensureAndroidDbStore()).seedBenchPeer(record,fill ? 10000 : 4900);
      page._openAndroidChat(record);""")
    edit('lib/private_lab.dart','      final status = await relay.discover();',
         """      final status = await relay.discover();
      if (measure || fill) await _renderReady(10000, 50);""")
    edit('lib/private_lab.dart',"'peer_key_id': parsed.keyId,",
         "'local_total':page._androidMessageCount, 'peer_key_id': parsed.keyId,")
    edit('lib/main.dart','              child: _buildAndroidChatPage(context),',
         '              child: _androidHomeTab == _AndroidHomeTab.contacts ? _buildAndroidContactsPage(context) : _buildAndroidChatPage(context),')
jni=app/'android/app/src/main/jniLibs/arm64-v8a'
jni.mkdir(parents=True)
shutil.copyfile(work/'libenvelope_ffi.so',jni/'libenvelope_ffi.so')
