// Opt-in host storage tests. These payloads exercise the UTF-8 queue byte
// budget, not the transport decoder. No signed delivery is claimed.
import 'dart:io';
import 'package:envelope_app/android_db_store.dart';
import 'package:envelope_app/android_mailbox_reliability.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:path/path.dart' as p;
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

const mib = 1024 * 1024;
void main() {
  sqfliteFfiInit();
  late Directory dir;
  late AndroidDbStore db;
  late Database raw;
  final now = DateTime.now().millisecondsSinceEpoch;
  Future<void> open() async {
    db = AndroidDbStore.forTesting(
      databaseFactory: databaseFactoryFfi,
      databaseDirectory: dir.path,
    );
    await db.init('test-only-unencrypted');
    raw = await databaseFactoryFfi.openDatabase(
      p.join(dir.path, 'envelope_chat_secure.db'),
    );
  }

  setUp(() async {
    dir = await Directory.systemTemp.createTemp('mailbox-budget-');
    await open();
  });
  tearDown(() async {
    await db.close();
    await dir.delete(recursive: true);
  });
  Future<void> reopen() async {
    await db.close();
    await open();
  }
  Future<int> scalar(String sql) async =>
      (await raw.rawQuery(sql)).single.values.single as int;
  Future<bool> stage(String id, int size, int offset) =>
      db.stageDeferredMailboxEnvelope(
        envelopeId: id, senderKeyId: 'sender', envelopeBase64: 'A' * size,
        reasonCode: 'missing_prerequisite', reasonDetail: 'waiting',
        nowUnixMs: now + offset,
      );
  Future<void> checkSize(int expected) async {
    expect(await scalar('SELECT SUM(length(envelope_b64)) FROM deferred_mailbox_envelopes'), expected);
    expect(await scalar('SELECT SUM(envelope_size_bytes) FROM deferred_mailbox_envelopes'), expected);
    expect(await db.relayHa.pendingResults(), isEmpty);
    expect(await db.getMessages(), isEmpty);
  }

  test('real tables keep bounded counts across eviction and reopening', () async {
    final batch = raw.batch();
    for (var i=0; i<999; i++) {
      batch.insert('mailbox_quarantine', AndroidMailboxQuarantineRecord(
        envelopeId:'q$i', senderKeyId:'sender', reasonCode:'invalid_payload',
        reasonDetail:'metadata', envelopeSha256:'00', envelopeSizeBytes:4,
        quarantinedAtUnixMs:now-2000+i,
      ).toJson());
    }
    for (var i=0; i<255; i++) {
      batch.insert('deferred_mailbox_envelopes', AndroidDeferredMailboxEnvelopeRecord(
        envelopeId:'e$i', senderKeyId:'sender', envelopeBase64:'AQID',
        reasonCode:'missing_prerequisite', reasonDetail:'waiting',
        envelopeSizeBytes:4, firstDeferredAtUnixMs:now-1000+i,
        lastAttemptAtUnixMs:now-1000+i,
      ).toJson());
    }
    await batch.commit(noResult:true);
    for (final i in [999,1000]) {
      await db.addMailboxQuarantine(envelopeId:'q$i',senderKeyId:'sender',
        reasonCode:'invalid_payload',reasonDetail:'test',envelopeBase64:'AQID',
        quarantinedAtUnixMs:now+i);
      expect(await scalar('SELECT COUNT(*) FROM mailbox_quarantine'), 1000);
    }
    expect(await db.getMailboxQuarantine('q0'), isNull);
    expect(await db.getMailboxQuarantine('q1'), isNotNull);
    expect(await stage('e255',4,2000), isTrue);
    expect(await stage('e256',4,2001), isTrue);
    await reopen();
    expect(await scalar('SELECT COUNT(*) FROM mailbox_quarantine'),1000);
    expect(await scalar('SELECT COUNT(*) FROM deferred_mailbox_envelopes'),256);
    expect(await db.getDeferredMailboxEnvelope('e0'), isNull);
    expect((await db.getMailboxQuarantine('e0'))!.reasonCode,'deferred_capacity_evicted');
    expect(await db.getMailboxQuarantine('q1'), isNull);
    expect(await db.getDeferredMailboxEnvelope('e256'),isNotNull);
    await checkSize(1024);
  });

  test('actual single and total byte limits, reopen and resume', () async {
    expect(await stage('large',12*mib+1,0),isFalse);
    expect((await db.getMailboxQuarantine('large'))!.reasonCode,'deferred_payload_too_large');
    expect(await stage('under',12*mib-1,1),isTrue);
    await checkSize(12*mib-1);
    await db.deleteDeferredMailboxEnvelope('under');
    for (var i=0; i<5; i++) {
      expect(await stage('body$i',12*mib,i+2),isTrue);
    }
    expect(await stage('tail',4*mib-1,7),isTrue);
    await checkSize(64*mib-1);
    expect(await stage('edge',1,8),isTrue);
    await reopen();
    await checkSize(64*mib);
    expect(await stage('cross',1,9),isTrue);
    await reopen();
    await checkSize(52*mib+1);
    expect(await db.getDeferredMailboxEnvelope('body0'),isNull);
    expect((await db.getMailboxQuarantine('body0'))!.reasonCode,'deferred_capacity_evicted');
    expect(await stage('continue',4,10),isTrue);
    await checkSize(52*mib+5);
  }, timeout: const Timeout(Duration(minutes:5)));
}
