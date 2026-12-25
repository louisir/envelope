import 'dart:io';

import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/android_db_store.dart';
import 'package:envelope_app/android_inbox_refresh.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

void main() {
  test('OFF08 order replay through a real SQLite chat page', () async {
    // Ranks only. Each group ends at a recorded list-source observation.
    // Click order approximates creation order. This does not replay elapsed
    // time, network operations, phone rendering or private message contents.
    const groups = <List<int>>[
      [86],
      [45, 22, 15, 30, 54, 78, 55, 35, 87, 79, 44, 25],
      [31, 49, 41, 65, 81, 12, 52, 63, 98, 58, 50, 95, 1],
      [75, 73, 70, 91, 6, 66, 59, 90, 33, 61, 60, 36],
      [42, 76, 100, 24, 74, 82, 34, 18, 5, 47, 38],
      [94, 29, 32, 4, 92, 46, 11, 84, 9, 96],
      [3, 2, 14, 7, 39, 62, 80, 77, 8, 72, 23],
      [71, 85, 26, 89, 53, 88, 27, 17, 69, 56, 20],
      [57, 68, 21, 13, 10, 64, 48, 97, 83, 67, 19],
      [40, 28, 16, 37, 43, 93, 99, 51],
    ];
    const missing = <int>{
      2,
      3,
      4,
      7,
      8,
      9,
      10,
      11,
      13,
      14,
      16,
      17,
      19,
      20,
      21,
      23,
      26,
      27,
      28,
      37,
      40,
      43,
    };
    const thread = (account: 'local', device: 'phone', peer: 'alice');
    final window = AndroidInboxWindow(pageSize: 50);
    sqfliteFfiInit();
    final dir = await Directory.systemTemp.createTemp('envelope-order-');
    final db = AndroidDbStore.forTesting(
      databaseFactory: databaseFactoryFfi,
      databaseDirectory: dir.path,
    );
    addTearDown(() async {
      await db.close();
      await dir.delete(recursive: true);
    });
    await db.init('test-only-unencrypted');
    final baseline = <int>{};
    final expanded = <int>{};
    window.begin(automatic: true, active: thread, cursor: null);
    for (final group in groups) {
      for (final rank in group) {
        final row = AndroidMessageRecord(
          envelopeId: 'replay-$rank',
          conversationId: 'account:alice:local',
          direction: 'incoming',
          peerKeyId: thread.peer,
          peerDisplayName: 'Peer',
          createdAtUnixMs: rank,
          messageCounter: rank,
          isRead: false,
          text: 'message-$rank',
          opaqueEnvelopeBase64: '',
        );
        final fresh = await db.addMessage(
          row,
          recipientIdentityKeyId: thread.device,
        );
        expect(fresh, isTrue);
        window.committed(active: thread, message: row, duplicate: !fresh);
      }
      final limit = window.limitFor(
        active: thread,
        peer: thread.peer,
        manual: 50,
      );
      final oldPage = await db.getChatPage(peerKeyId: thread.peer, limit: 50);
      final newPage = await db.getChatPage(
        peerKeyId: thread.peer,
        limit: limit,
      );
      baseline.addAll(oldPage.messages.map((m) => m.createdAtUnixMs));
      expanded.addAll(newPage.messages.map((m) => m.createdAtUnixMs));
    }
    window.finish(null);
    final ranks = {for (var i = 1; i <= 100; i++) i};
    expect(ranks.difference(baseline), missing);
    expect(baseline.length, 78);
    expect(expanded, ranks);
    expect(window.limitFor(active: thread, peer: thread.peer, manual: 50), 100);
    expect(await db.getIncomingMessageCountsByPeer(), {'alice': 100});
  });
}
