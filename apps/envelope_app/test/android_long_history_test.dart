import 'dart:convert';
import 'dart:io';

import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/android_db_store.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:path/path.dart' as p;
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

// Exercise the app's actual SQLite reads in an isolated host database.
// The timings exclude SQLCipher, app startup, layout, and device I/O.
void main() {
  sqfliteFfiInit();
  const measure = bool.fromEnvironment('ENVELOPE_HISTORY_DIAGNOSTICS');
  const pageSize = 50;
  const peer = 'history-test';

  AndroidMessageRecord row(int i, {String contact = peer}) {
    final incoming = i.isEven;
    return AndroidMessageRecord(
      envelopeId: 'message-$i',
      peerKeyId: contact,
      peerDisplayName: 'Test',
      conversationId: 'direct-$contact',
      direction: incoming ? 'incoming' : 'outgoing',
      isRead: !incoming,
      deliveryStatus: incoming
          ? AndroidDeliveryStatus.received
          : AndroidDeliveryStatus.serverMailbox,
      // Ties straddle page boundaries. The app orders ties by insertion.
      createdAtUnixMs: 1700000000000 + i ~/ 7,
      messageCounter: i + 1,
      text: '测试消息 $i',
      opaqueEnvelopeBase64: '',
    );
  }

  for (final size in [4900, 10000]) {
    test('stable page boundaries and reopen with $size local rows', () async {
      final directory = await Directory.systemTemp.createTemp('env-history-');
      final store = AndroidDbStore.forTesting(
        databaseFactory: databaseFactoryFfi,
        databaseDirectory: directory.path,
      );
      addTearDown(() async {
        await store.close();
        await directory.delete(recursive: true);
      });
      await store.init('host-test-only');
      final raw = await databaseFactoryFfi.openDatabase(
        p.join(directory.path, 'envelope_chat_secure.db'),
      );
      for (var start = 0; start < size; start += 500) {
        final batch = raw.batch();
        for (var i = start; i < start + 500 && i < size; i++) {
          batch.insert('messages', row(i).toJson());
        }
        await batch.commit(noResult: true);
      }
      await store.upsertMessage(row(size + 1, contact: 'other'));
      final order = List<int>.generate(size, (i) => i)
        ..sort((a, b) {
          final byTime = (b ~/ 7).compareTo(a ~/ 7);
          return byTime != 0 ? byTime : a.compareTo(b);
        });
      final newestFirst = order.map((i) => 'message-$i').toList();
      final reopen = <int>[];
      final first = <int>[];
      final more = <int>[];
      for (var i = 0; i < (measure ? 20 : 1); i++) {
        await store.close();
        final clock = Stopwatch()..start();
        await store.init('host-test-only');
        reopen.add(clock.elapsedMicroseconds);
      }
      Future<void> check(int limit, List<int> timings) async {
        final clock = Stopwatch()..start();
        final page = await store.getChatPageWithPending(
          peerKeyId: peer,
          limit: limit,
        );
        timings.add(clock.elapsedMicroseconds);
        expect(page.total, size);
        expect(page.pendingCount, 0);
        expect(
          page.messages.reversed.map((m) => m.envelopeId),
          orderedEquals(newestFirst.take(limit)),
        );
      }

      for (var i = 0; i < (measure ? 30 : 1); i++) {
        await check(pageSize, first);
        await check(pageSize * 2, more);
      }
      final all = <String>[];
      for (var offset = 0; offset < size; offset += pageSize) {
        final rows = await store.getMessages(
          peerKeyId: peer,
          excludeGroupConversations: true,
          limit: pageSize,
          offset: offset,
        );
        all.addAll(rows.reversed.map((m) => m.envelopeId));
      }
      expect(all, orderedEquals(newestFirst));
      expect((await store.getIncomingMessageCountsByPeer())[peer], size ~/ 2);
      // Re-read the expanding window after an arrival between page requests.
      final fresh = row(size + 14);
      await store.upsertMessage(fresh);
      final updated = await store.getChatPage(peerKeyId: peer, limit: 101);
      expect(updated.total, size + 1);
      expect(updated.messages.last.envelopeId, fresh.envelopeId);
      expect(
        updated.messages.reversed.skip(1).map((m) => m.envelopeId),
        orderedEquals(newestFirst.take(100)),
      );
      if (measure) {
        final report = jsonEncode({
          'rows': size,
          'pages': size ~/ pageSize,
          'reopen_us': reopen,
          'first_50_us': first,
          'expand_100_us': more,
        });
        // ignore: avoid_print
        print('HISTORY_HOST $report');
      }
    });
  }
}
