import 'dart:io';

import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/android_db_store.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:path/path.dart' as p;
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

void main() {
  sqfliteFfiInit();
  late Directory directory;
  late AndroidDbStore store;
  late Database raw;
  const names = [
    'idx_messages_peer_created',
    'idx_messages_unread',
    'idx_messages_pending',
  ];

  Future<void> open() async {
    await store.init('test-only-unencrypted');
    raw = await databaseFactoryFfi.openDatabase(
      p.join(directory.path, 'envelope_chat_secure.db'),
    );
  }

  setUp(() async {
    directory = await Directory.systemTemp.createTemp('envelope-index-test-');
    store = AndroidDbStore.forTesting(
      databaseFactory: databaseFactoryFfi,
      databaseDirectory: directory.path,
    );
    await open();
  });
  tearDown(() async {
    await store.close();
    await directory.delete(recursive: true);
  });

  Future<List<String>> indexes() async => [
    for (final row in await raw.rawQuery('PRAGMA index_list(messages)'))
      row['name'] as String,
  ];
  Future<List<Map<String, Object?>>> snapshot() =>
      raw.rawQuery('SELECT rowid, * FROM messages ORDER BY rowid');

  test('v15 reopen preserves rows, tied pages, group filtering and queues', () async {
    expect(await indexes(), containsAll(names));
    for (final name in names) {
      await raw.execute('DROP INDEX $name');
    }
    await store.upsertGroup(
      const AndroidGroupRecord(
        groupId: 'team',
        name: 'Team',
        ownerKeyId: 'alice',
        policy: AndroidGroupPolicy.normal,
        epoch: 1,
        createdAtUnixMs: 1,
        updatedAtUnixMs: 1,
      ),
    );
    // Insertion, ID and conversation order deliberately disagree.
    final batch = raw.batch();
    for (var i = 0; i < 117; i++) {
      final incoming = i.isOdd;
      batch.insert(
        'messages',
        AndroidMessageRecord(
          envelopeId: 'id-${116 - i}',
          peerKeyId: i % 9 == 0 ? 'bob' : 'alice',
          peerDisplayName: 'Peer',
          conversationId: i % 7 == 0 ? 'team' : 'direct-${i % 3}',
          direction: incoming ? 'incoming' : 'outgoing',
          isRead: !incoming || i % 5 == 0,
          deliveryStatus: incoming
              ? AndroidDeliveryStatus.received
              : i % 4 == 0
              ? AndroidDeliveryStatus.pending
              : AndroidDeliveryStatus.serverMailbox,
          createdAtUnixMs: i % 11 == 0 ? 21 : 20,
          messageCounter: i + 1,
          text: 'synth-$i',
          opaqueEnvelopeBase64: '',
        ).toJson(),
      );
    }
    await batch.commit(noResult: true);
    const where =
        'peer_key_id = ? AND conversation_id NOT IN (SELECT group_id FROM groups)';
    final oldRows = await snapshot();
    final oldPage = await raw.query(
      'messages',
      where: where,
      whereArgs: ['alice'],
      orderBy: 'created_at_unix_ms DESC',
      limit: 50,
    );
    final oldNext = await raw.query(
      'messages',
      where: where,
      whereArgs: ['alice'],
      orderBy: 'created_at_unix_ms DESC',
      limit: 50,
      offset: 50,
    );
    final oldPending = await raw.query(
      'messages',
      where: 'direction = ? AND delivery_status = ?',
      whereArgs: ['outgoing', 'pending'],
      orderBy: 'created_at_unix_ms ASC',
    );
    final peerCounts = await store.getIncomingMessageCountsByPeer();
    final conversationCounts = await store
        .getIncomingMessageCountsByConversation();
    final group = await store.getChatPage(groupId: 'team', limit: 5);
    final mailbox = await store.getServerMailboxMessages(limit: 5);
    final latest = await store.getLatestOutgoingMessage();
    Iterable<String> ids(List<AndroidMessageRecord> rows) =>
        rows.map((row) => row.envelopeId);
    for (var attempt = 0; attempt < 2; attempt++) {
      await store.close();
      await open();
      expect(await indexes(), containsAll(names));
      expect(await snapshot(), oldRows);
      final page = await store.getChatPage(peerKeyId: 'alice', limit: 50);
      expect(page.total, oldPage.length + oldNext.length);
      expect(
        ids(page.messages),
        oldPage.reversed.map((row) => row['envelope_id']),
      );
      final next = await store.getMessages(
        peerKeyId: 'alice',
        excludeGroupConversations: true,
        limit: 50,
        offset: 50,
      );
      expect(ids(next), oldNext.reversed.map((row) => row['envelope_id']));
      final team = await store.getChatPage(groupId: 'team', limit: 5);
      expect(team.total, group.total);
      expect(ids(team.messages), ids(group.messages));
      expect(await store.getIncomingMessageCountsByPeer(), peerCounts);
      expect(
        await store.getIncomingMessageCountsByConversation(),
        conversationCounts,
      );
      expect(await store.getPendingMessageCount(), oldPending.length);
      expect(
        ids(await store.getPendingMessages()),
        oldPending.map((row) => row['envelope_id']),
      );
      expect(ids(await store.getServerMailboxMessages(limit: 5)), ids(mailbox));
      expect(
        (await store.getLatestOutgoingMessage())?.envelopeId,
        latest?.envelopeId,
      );
    }
    expect(
      await store.markIncomingMessagesRead(peerKeyId: 'alice'),
      peerCounts['alice'],
    );
    expect(await store.getIncomingMessageCountsByPeer(), {
      'bob': peerCounts['bob'],
    });
    expect(
      await store.markIncomingMessagesRead(conversationId: 'team'),
      conversationCounts['team'],
    );
    await store.updateMessageDelivery(
      envelopeId: oldPending.first['envelope_id'] as String,
      deliveryStatus: AndroidDeliveryStatus.sent,
    );
    expect(await store.getPendingMessageCount(), oldPending.length - 1);
  });
}
