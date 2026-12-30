import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart' as crypto;

import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/android_db_store.dart';
import 'package:envelope_app/android_multi_device.dart';
import 'package:envelope_app/android_multi_device_outbox.dart';
import 'package:envelope_app/android_relay_ha_client.dart';
import 'package:envelope_app/android_relay_ha_store.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:path/path.dart' as p;
// Observe SQLite's first failure before automatic transaction rollback.
// ignore: depend_on_referenced_packages
import 'package:sqflite_common/sqflite_logger.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

// Count actual SQL calls made by the fresh dispatch only. Delegate to the
// suite's real SQLite store so the JOIN, NULLs and durable keys are tested.
class _FreshSql extends Fake implements Database {
  _FreshSql(this.db);
  final Database db;
  int queries = 0;
  int joins = 0;
  Future<void> Function()? afterListing;

  @override
  Future<List<Map<String, Object?>>> query(
    String table, {
    bool? distinct,
    List<String>? columns,
    String? where,
    List<Object?>? whereArgs,
    String? groupBy,
    String? having,
    String? orderBy,
    int? limit,
    int? offset,
  }) async {
    queries++;
    final rows = await db.query(
      table,
      distinct: distinct,
      columns: columns,
      where: where,
      whereArgs: whereArgs,
      groupBy: groupBy,
      having: having,
      orderBy: orderBy,
      limit: limit,
      offset: offset,
    );
    if (where == 'logical_message_id = ?') {
      expect(columns, isNot(contains('envelope_b64')));
      await afterListing?.call();
    }
    return rows;
  }

  @override
  Future<List<Map<String, Object?>>> rawQuery(
    String sql, [
    List<Object?>? arguments,
  ]) {
    expect(sql, contains('LEFT JOIN metadata'));
    joins++;
    return db.rawQuery(sql, arguments);
  }
}

class _FreshDb extends Fake implements AndroidDbStore {
  _FreshDb(Database db) : relayHa = AndroidRelayHaStore(db);
  @override
  final AndroidRelayHaStore relayHa;
}

void main() {
  sqfliteFfiInit();
  late Directory directory;
  late AndroidDbStore db;
  const mirrorPeer = AndroidContactRecord(
    keyId: 'peer',
    displayName: 'Peer',
    contactJson: '{"key_id":"peer","display_name":"Peer"}',
  );
  RelayOutgoingEnvelope intent(
    String id, {
    int expiry = 10000,
    String logical = 'sync',
    String recipient = 'other-device',
  }) => RelayOutgoingEnvelope(
    clusterId: 'cluster',
    senderKeyId: 'local-device',
    recipientKeyId: recipient,
    envelopeId: id,
    operationId: 'send-$id',
    logicalMessageId: logical,
    envelopeBase64: 'AQID',
    createdAt: 1,
    notAfter: expiry,
  );
  Map<String, Object?> event(
    String sender,
    String id, {
    String text = 'hello',
  }) => {
    'sender_account_id': sender,
    'recipient_account_id': 'local',
    'logical_message_id': id,
    'sender_device_id': 'sender-device',
    'event_kind': 'chat_text',
    'conversation_id': 'account:local:$sender',
    'payload': {'text': text},
  };
  Future<void> replicate(RelayOutgoingEnvelope row) =>
      db.relayHa.applyStorageEvidence(
        jsonEncode({
          ...row.toRow(),
          'protocol_version': 2,
          'storage_state': 'replicated',
          'not_after': row.notAfter.toString(),
        }),
        pollingReplicated: true,
        verify: (json) async => multiDeviceMap(jsonDecode(json)),
      );
  Future<void> deliver(RelayOutgoingEnvelope row) =>
      db.relayHa.applyRecipientResult(
        jsonEncode({
          'version': 2,
          'sender_key_id': row.senderKeyId,
          'recipient_key_id': row.recipientKeyId,
          'envelope_id': row.envelopeId,
          'envelope_sha256': row.envelopeSha256,
          'received_at': '9',
          'result_id': 'result-${row.envelopeId}',
          'result_sequence': '1',
          'outcome': 'delivered',
        }),
        verify: (json) async => multiDeviceMap(jsonDecode(json)),
      );
  Map<String, Object?> opened(
    String transport,
    int counter,
    Map<String, Object?> event,
  ) => {
    'envelope_id': transport,
    'sender_key_id': 'device-${event['sender_account_id']}',
    'recipient_key_id': 'local-device',
    'message_counter': counter,
    'event': event,
  };
  AndroidMessageRecord message(
    Map<String, Object?> ev, {
    String direction = 'incoming',
  }) => AndroidMessageRecord(
    envelopeId: '${ev['sender_account_id']}:${ev['logical_message_id']}',
    conversationId: ev['conversation_id'] as String,
    direction: direction,
    peerKeyId: ev['sender_account_id'] as String,
    peerDisplayName: 'Peer',
    createdAtUnixMs: 1,
    messageCounter: 1,
    text: multiDeviceMap(ev['payload'])['text'] as String,
    opaqueEnvelopeBase64: '',
  );
  Future<bool> commit(
    String id,
    int counter,
    Map<String, Object?> ev, {
    String direction = 'incoming',
  }) => db.commitMultiDeviceIncoming(
    opened: opened(id, counter, ev),
    envelopeBase64: 'AQID',
    message: message(ev, direction: direction),
  );
  Map<String, Object?> contact(int revision, String author, String remark) => {
    'contact': {'key_id': 'peer', 'display_name': 'Peer'},
    'remark': remark,
    'revision': revision,
    'author_device_id': author,
  };
  Future<void> applyContact(String id, Map<String, Object?> entry) =>
      db.commitMultiDeviceIncoming(
        opened: opened(id, id.hashCode & 0xffff, {
          ...event('local', id),
          'event_kind': 'contact_sync',
          'conversation_id': 'local',
          'payload': {
            'contacts': [entry],
          },
        }),
        envelopeBase64: 'AQID',
        contacts: [entry],
      );

  setUp(() async {
    directory = await Directory.systemTemp.createTemp(
      'envelope-multi-device-db-',
    );
    db = AndroidDbStore.forTesting(
      databaseFactory: databaseFactoryFfi,
      databaseDirectory: directory.path,
    );
    await db.init('test-only-unencrypted');
  });
  tearDown(() async {
    await db.close();
    await directory.delete(recursive: true);
  });

  test('identity cleanup removes pending sends, messages and unsent results on reopen', () async {
    final old = intent('before-replacement');
    await db.relayHa.stageOutgoing([old]);
    final ev = event('peer', 'incoming');
    await db.commitMultiDeviceIncoming(
      opened: opened('incoming-envelope', 1, ev),
      envelopeBase64: 'AQID',
      message: message(ev),
    );
    await db.close();
    await db.init('test-only-unencrypted');
    expect(await db.relayHa.pendingOutgoing(includeExpired: true), hasLength(1));
    expect(await db.relayHa.pendingResults(), hasLength(1));
    expect(await db.getMessages(), hasLength(1));
    await db.clearAll();
    await db.close();
    await db.init('test-only-unencrypted');
    expect(await db.relayHa.pendingOutgoing(includeExpired: true), isEmpty);
    expect(await db.relayHa.pendingResults(), isEmpty);
    expect(await db.getMessages(), isEmpty);
    expect(await db.pendingMultiDeviceIncoming(), isEmpty);
  });

  test('group fanout authorizes selected accounts and mirrors atomically', () async {
    const gid = 'grp-test';
    final action = {'group':gid,'actor':'local','id':'g1','kind':'create','epoch':0,'time':1};
    final step = {
      'self': {'key_id':'local','display_name':'Me'},
      'targets':['first','second'],
      'base':0,
      'log':[action],
      'state':{'group':gid,'name':'G','owner':'local','policy':'normal','epoch':1,
        'active':true,'created':1,'updated':1,'avatar':'G',
        'members':{'local':'active','first':'pending','second':'pending'}},
    };
    final ev={...event('local','g1'),'event_kind':'account_group_v1','payload':{'action':action}};
    Future<void> stage(List<String> accounts) => db.stageMultiDeviceOutgoing(
      event:ev,groupStep:step,message:null,
      envelopes:[for(final k in accounts)intent('e-$k',recipient:'d-$k',logical:'local:g1')],
      recipients:{for(final k in accounts)'d-$k':(
        account:k,contact:jsonEncode({'key_id':'d-$k'}),binding:jsonEncode([k,'d-$k','dev',1]))},
    );
    await expectLater(stage(['local','first']),throwsStateError);
    await expectLater(stage(['first','second','third','local']),throwsStateError);
    expect(await db.getGroups(),isEmpty);
    expect(await db.relayHa.pendingOutgoing(includeExpired:true),isEmpty);
    await stage(['local','first','second']);
    expect((await db.relayHa.pendingOutgoing(includeExpired:true)),hasLength(3));
    expect((await db.getGroups()).single.groupId,gid);
    expect((await db.deviceHistory()).groups.single,[action]);
  });

  test('file parts survive restart, bad digest rolls back and replay is inert', () async {
    final bytes = Uint8List(512 * 1024 + 1)..last = 7;
    final transfer = 'c' * 32;
    final first = event('peer', transfer);
    var saved = 0;
    Future<bool> part(int index, {bool bad = false, bool badPart = false}) {
      final data = index == 0 ? bytes.sublist(0, bytes.length - 1) : [7];
      if (bad) data[0] = 1;
      final ev = {
        ...event('peer', index == 0 ? transfer : '$transfer-$index'),
        'event_kind': 'chat_file',
        'payload': {
          'transfer': transfer,
          'index': index,
          'size': bytes.length,
          'sha256': crypto.sha256.convert(bytes).toString(),
          'data': base64Encode(data),
          'part_hash': badPart ? '0' * 64 : crypto.sha256.convert(data).toString(),
          'text': 'file',
          'name': 'sample.bin',
          'mime': 'application/octet-stream',
        },
      };
      return db.commitMultiDeviceIncoming(
        opened: opened('file-$index', index + 1, ev),
        envelopeBase64: 'AQID',
        message: message(ev),
        saveFile: (complete) async {
          expect(complete, orderedEquals(bytes));
          saved++;
          return message(first);
        },
      );
    }

    await part(1);
    final partial = (await db.relayHa.pendingResults()).single;
    expect(partial['outcome'], 'deferred');
    expect(jsonDecode(partial['descriptor_json'] as String)['reason_code'], 'FILE_INCOMPLETE');
    await db.close();
    await db.init('test-only-unencrypted');
    await expectLater(db.deviceHistory(), throwsStateError);
    await expectLater(part(0, badPart: true), throwsFormatException);
    await expectLater(part(0, bad: true), throwsFormatException);
    expect(await part(1), isFalse);
    expect((await db.relayHa.pendingResults()).single['result_id'], partial['result_id']);
    expect(saved, 0);
    await part(0);
    await part(1);
    final receipts = await db.relayHa.pendingResults();
    expect(receipts, hasLength(2));
    expect(receipts.map((r) => r['outcome']), everyElement('delivered'));
    expect(receipts.singleWhere((r) => r['envelope_id'] == 'file-1')['result_sequence'], '2');
    final archive = await db.deviceHistory();
    expect(archive.events, hasLength(2));
    expect(archive.messages.single.envelopeId, 'peer:$transfer');
    expect(saved, 1);
  });

  test('read sync is self-only, exact, durable and handles read before body', () async {
    final peer = 'a' * 32;
    final first = event(peer, '1' * 32);
    final second = event(peer, '2' * 32);
    final late = event(peer, '3' * 32);
    Future<void> receive(Map<String, Object?> ev, int counter) async {
      await db.commitMultiDeviceIncoming(
        opened: opened('chat-$counter', counter, ev),
        envelopeBase64: 'AQID',
        message: message(ev).copyWith(isRead: false),
      );
    }
    Map<String, Object?> reads(String id, List<String> ids) => {
      ...event('local', id),
      'event_kind': 'read_sync',
      'conversation_id': 'local',
      'payload': {'read_ids': ids},
    };
    final id1 = message(first).envelopeId;
    final id2 = message(second).envelopeId;
    final id3 = message(late).envelopeId;
    final sync = reads('sync', [id1, id3]);
    validateMultiDeviceApplicationEvent(sync, 'local');
    for (final invalid in [
      {...sync, 'sender_account_id': peer},
      {...sync, 'recipient_account_id': peer},
      {...sync, 'conversation_id': peer},
      reads('bad', [id1, id1]),
      reads('bad', ['unqualified']),
      reads('bad', []),
    ]) {
      expect(() => validateMultiDeviceApplicationEvent(invalid, 'local'),
          throwsA(isA<AndroidMultiDeviceRejected>()));
    }
    await receive(first, 1);
    await receive(second, 2);
    Future<bool> apply() => db.commitMultiDeviceIncoming(
      opened: opened('read-sync', 1, sync), envelopeBase64: 'AQID',
    );
    expect(await apply(), isTrue);
    expect(await apply(), isFalse);
    await db.close();
    await db.init('test-only-unencrypted');
    await receive(late, 3);
    final messages = await db.getMessages();
    expect({for (final m in messages) m.envelopeId: m.isRead},
        {id1: true, id2: false, id3: true});
    expect(await db.pendingReadIds(), isEmpty);
    expect(await db.markIncomingMessagesRead(peerKeyId: peer, localAccountId: 'local'), 1);
    await db.close();
    await db.init('test-only-unencrypted');
    expect(await db.pendingReadIds(), [id2]);
    await db.stageMultiDeviceOutgoing(
      message: null, event: reads('out', [id2]),
      envelopes: [intent('read-to-sibling', logical: 'local:out')],
    );
    expect(await db.pendingReadIds(), isEmpty);
  });

  test('chat refresh batches preserve empty results', () async {
    final directoryRows = await db.getChatDirectory();
    expect(directoryRows.contacts, isEmpty);
    expect(directoryRows.groups, isEmpty);
    expect(directoryRows.groupMembers, isEmpty);
    final activity = await db.getChatActivity();
    expect(activity.incomingCounts, isEmpty);
    expect(activity.incomingConversationCounts, isEmpty);
    expect(activity.sealHistory, isEmpty);
  });

  test('directory batch matches ordered standalone reads including inactive groups', () async {
    await db.upsertContact(mirrorPeer);
    await db.upsertContact(
      const AndroidContactRecord(
        keyId: 'other',
        displayName: 'Zed',
        remark: 'Alice',
        contactJson: '{}',
      ),
    );
    for (final id in ['team', 'archive']) {
      await db.upsertGroup(
        AndroidGroupRecord(
          groupId: id,
          name: id == 'archive' ? '' : 'Team',
          ownerKeyId: 'other',
          policy: 'open',
          epoch: 2,
          createdAtUnixMs: 1,
          updatedAtUnixMs: 2,
          isActive: id == 'team',
        ),
      );
      for (final key in ['peer', 'other']) {
        await db.upsertGroupMember(
          AndroidGroupMemberRecord(
            groupId: id,
            keyId: key,
            displayName: key == 'peer' ? 'Peer' : 'Zed',
            contactJson: '{}',
            role: key == 'peer' ? 'member' : 'owner',
            status: key == 'peer' ? 'removed' : 'active',
            trustState: key == 'peer' ? 'unverified' : 'verified',
            updatedAtUnixMs: 2,
          ),
        );
      }
    }
    final contacts = await db.getContacts();
    final groups = await db.getGroups();
    final members = await db.getGroupMembers();
    final rows = await db.getChatDirectory();
    expect(
      rows.contacts.map((c) => c.toJson()),
      contacts.map((c) => c.toJson()),
    );
    expect(rows.groups.map((g) => g.toJson()), groups.map((g) => g.toJson()));
    expect(
      rows.groupMembers.map((m) => m.toJson()),
      members.map((m) => m.toJson()),
    );
    expect(rows.contacts.map((c) => c.keyId), ['other', 'peer']);
    expect(rows.groups.map((g) => g.groupId), ['team', 'archive']);
    expect(rows.groups.last.isActive, isFalse);
    expect(rows.groupMembers.map((m) => '${m.groupId}:${m.keyId}'), [
      'archive:other',
      'archive:peer',
      'team:other',
      'team:peer',
    ]);
    final scoped = await db.getGroupMembers(groupId: ' team ');
    expect(scoped.map((m) => m.keyId), ['other', 'peer']);
  });

  test(
    'activity batch preserves unread domains, deletion flags and seal limit',
    () async {
      await db.upsertGroup(
        const AndroidGroupRecord(
          groupId: 'team',
          name: 'Team',
          ownerKeyId: 'alice',
          policy: 'open',
          epoch: 1,
          createdAtUnixMs: 1,
          updatedAtUnixMs: 1,
        ),
      );
      for (var i = 0; i < 5; i++) {
        final row = message(
          event('alice', 'msg-$i'),
          direction: i == 4 ? 'outgoing' : 'incoming',
        );
        await db.upsertMessage(
          row.copyWith(
            conversationId: i == 2 ? 'team' : row.conversationId,
            isRead: i == 3,
          ),
        );
      }
      final raw = await databaseFactoryFfi.openDatabase(
        p.join(directory.path, 'envelope_chat_secure.db'),
      );
      final seeds = raw.batch();
      for (var i = 1; i <= 101; i++) {
        final seal = AndroidSealedEnvelopeRecord(
          envelopeId: 'seal-$i',
          kind: 'file',
          recipientKeyId: 'alice',
          recipientDisplayName: 'Alice',
          createdAtUnixMs: i,
          messageCounter: i,
          payloadSize: 1,
          envelopeSize: 2,
          path: 'file-$i',
          deletedAtUnixMs: i == 101 ? 102 : null,
        );
        seeds.insert('sealed_envelopes', seal.toJson());
      }
      await seeds.commit(noResult: true);
      // Match the possible group deactivation between the two refresh phases.
      expect((await db.getChatDirectory()).groups.single.isActive, isTrue);
      await db.deactivateGroup('team');
      final byPeer = await db.getIncomingMessageCountsByPeer();
      final byConversation = await db.getIncomingMessageCountsByConversation();
      final seals = await db.getSealedEnvelopes();
      final activity = await db.getChatActivity();
      expect(activity.incomingCounts, byPeer);
      expect(activity.incomingConversationCounts, byConversation);
      expect(
        activity.sealHistory.map((s) => s.toJson()),
        seals.map((s) => s.toJson()),
      );
      expect(activity.incomingCounts, {'alice': 2});
      expect(activity.incomingConversationCounts, {
        'account:local:alice': 2,
        'team': 1,
      });
      expect(activity.sealHistory, hasLength(100));
      expect(activity.sealHistory.first.envelopeId, 'seal-101');
      expect(activity.sealHistory.first.isDeleted, isTrue);
      expect(activity.sealHistory.last.envelopeId, 'seal-2');
      expect(
        (await db.getSealedEnvelopes(limit: 1)).single.envelopeId,
        'seal-101',
      );
      expect(await db.markIncomingMessagesRead(peerKeyId: 'alice'), 2);
      final after = await db.getChatActivity();
      expect(after.incomingCounts, isEmpty);
      expect(after.incomingConversationCounts, {'team': 1});
    },
  );

  test(
    'refresh propagates intermediate and final query errors, then recovers',
    () async {
      final raw = await databaseFactoryFfi.openDatabase(
        p.join(directory.path, 'envelope_chat_secure.db'),
      );
      await db.upsertContact(mirrorPeer);
      final failure = throwsA(isA<DatabaseException>());
      await raw.execute('ALTER TABLE groups RENAME TO missing_groups');
      await expectLater(db.getGroups(), failure);
      await expectLater(db.getChatDirectory(), failure);
      await raw.execute('ALTER TABLE missing_groups RENAME TO groups');
      expect((await db.getChatDirectory()).contacts.single.keyId, 'peer');
      await raw.execute('ALTER TABLE sealed_envelopes RENAME TO missing_seals');
      await expectLater(db.getSealedEnvelopes(), failure);
      await expectLater(db.getChatActivity(), failure);
      await raw.execute('ALTER TABLE missing_seals RENAME TO sealed_envelopes');
      expect((await db.getChatActivity()).sealHistory, isEmpty);
    },
  );

  test('visible page and total exclude group and other contacts; no read mutation', () async {
    await db.upsertGroup(const AndroidGroupRecord(
      groupId: 'team',
      name: 'Team',
      ownerKeyId: 'alice',
      policy: 'open',
      epoch: 1,
      createdAtUnixMs: 1,
      updatedAtUnixMs: 1,
    ));
    for (var i = 0; i < 5; i++) {
      final row = message(event(i == 4 ? 'bob' : 'alice', 'msg-$i'));
      await db.upsertMessage(row.copyWith(
        createdAtUnixMs: i + 1,
        conversationId: i == 3 ? 'team' : row.conversationId,
        isRead: false,
      ));
    }
    final page = await db.getChatPage(peerKeyId: 'alice', limit: 2);
    expect(page.total, 3);
    expect(page.messages.map((row) => row.createdAtUnixMs), [2, 3]);
    final team = await db.getChatPage(groupId: 'team', limit: 2);
    expect(team.total, 1);
    expect(team.messages.single.createdAtUnixMs, 4);
    expect(await db.getIncomingMessageCountsByPeer(), {'alice': 3, 'bob': 1});
    expect(await db.markIncomingMessagesRead(peerKeyId: 'alice'), 3);
    expect(await db.getIncomingMessageCountsByPeer(), {'bob': 1});
    expect((await db.getIncomingMessageCountsByConversation())['team'], 1);
    expect((await db.getChatPage(peerKeyId: 'empty', limit: 1)).total, 0);
    await expectLater(db.getChatPage(limit: 1), throwsArgumentError);
    await expectLater(
      db.getChatPage(peerKeyId: 'alice', groupId: 'team', limit: 1),
      throwsArgumentError,
    );
  });

  test('outbox delivery summary uses a covering index after upgrade', () async {
    Future<Database> openRaw() => databaseFactoryFfi.openDatabase(
      p.join(directory.path, 'envelope_chat_secure.db'),
    );
    final old = await openRaw();
    await old.execute('DROP INDEX idx_ha_delivery_projection');
    await old.execute(
      'CREATE INDEX idx_relay_ha_outbox_logical '
      'ON relay_ha_outbox(logical_message_id, sender_key_id)',
    );
    await db.close();
    await db.init('test-only-unencrypted');
    final raw = await openRaw();
    final plan = await raw.rawQuery(
      'EXPLAIN QUERY PLAN SELECT recipient_key_id, delivery_state, storage_state '
      'FROM relay_ha_outbox WHERE sender_key_id = ? AND logical_message_id = ?',
      ['sender', 'file'],
    );
    expect(plan.single['detail'], contains('COVERING INDEX idx_ha_delivery_projection'));
    expect(
      await raw.rawQuery(
        "SELECT name FROM sqlite_master WHERE name = 'idx_relay_ha_outbox_logical'",
      ),
      isEmpty,
    );
  });

  test('inbox pages preserve order across byte and key limits', () async {
    final large = base64.encode(Uint8List(640 * 1024));
    final batch = (await databaseFactoryFfi.openDatabase(
      p.join(directory.path, 'envelope_chat_secure.db'),
    )).batch();
    for (var i = 0; i < 263; i++) {
      await db.queueMultiDeviceIncoming(
        envelopeId: 'id-${262 - i}',
        senderKeyId: 'sender',
        envelopeBase64: i < 3 ? large : 'AQID',
        batch: batch,
      );
    }
    await batch.commit(noResult: true);
    final queue = await db.pendingMultiDeviceIncoming();
    expect(queue.map((row) => row['envelope_id']),
        List.generate(263, (i) => 'id-${262 - i}'));
    expect(queue.take(3).every((row) => row['envelope_b64'] == large), isTrue);
    expect(queue.skip(3).every((row) => row['envelope_b64'] == 'AQID'), isTrue);
  });

  test('inbox index preserves legacy and composite rows in insertion order',
      () async {
    Future<Database> openRaw() => databaseFactoryFfi.openDatabase(
      p.join(directory.path, 'envelope_chat_secure.db'),
    );
    final raw = await openRaw();
    // Simulate a v15 database containing an undrained inbox before upgrade.
    await raw.execute('DROP INDEX idx_metadata_pending_inbox');
    Future<void> legacy(String key, String id) async {
      await raw.insert('metadata', {
        'key': key,
        'value': jsonEncode({
          'sender_key_id': 'old',
          'envelope_id': id,
          'envelope_b64': 'AQID',
        }),
      });
    }

    await legacy('multi-device-inbox:z', 'z');
    await db.queueMultiDeviceIncoming(
      senderKeyId: 'z-device',
      envelopeId: 'shared',
      envelopeBase64: 'AQID',
    );
    await raw.insert('metadata', {
      'key': 'multi-device-inbox-other',
      'value': 'not inbox JSON',
    });
    await legacy('MULTI-device-InBox:a', 'a');
    await db.queueMultiDeviceIncoming(
      senderKeyId: 'a-device',
      envelopeId: 'shared',
      envelopeBase64: 'BAUG',
    );
    final before = await raw.query(
      'metadata',
      columns: ['value'],
      where: 'key LIKE ?',
      whereArgs: ['multi-device-inbox:%'],
      orderBy: 'rowid ASC',
    );
    await db.close();
    db = AndroidDbStore.forTesting(
      databaseFactory: databaseFactoryFfi,
      databaseDirectory: directory.path,
    );
    await db.init('test-only-unencrypted');
    final after = await db.pendingMultiDeviceIncoming();
    expect(after, before.map((row) => jsonDecode(row['value'] as String)));
    expect(after.map((row) => row['envelope_id']), ['z', 'shared', 'a', 'shared']);
    expect(after.map((row) => row['sender_key_id']), [
      'old', 'z-device', 'old', 'a-device',
    ]);
    final reopened = await openRaw();
    final plan = await reopened.rawQuery('''
      EXPLAIN QUERY PLAN SELECT value FROM metadata
      WHERE key LIKE ? AND substr(key,1,19) COLLATE NOCASE = 'multi-device-inbox:'
      ORDER BY rowid ASC
    ''', ['multi-device-inbox:%']);
    expect(plan.any((row) {
      final detail = row['detail'].toString();
      return detail.contains('SEARCH') && detail.contains('idx_metadata_pending_inbox');
    }), isTrue);
  });

  for (final state in ['none', 'active', 'inactive']) {
    test('preview and full refresh agree on group table state $state', () async {
      if (state != 'none') {
        await db.upsertGroup(const AndroidGroupRecord(
          groupId: 'team',
          name: 'Team',
          ownerKeyId: 'alice',
          policy: 'open',
          epoch: 1,
          createdAtUnixMs: 1,
          updatedAtUnixMs: 1,
        ));
        if (state == 'inactive') await db.deactivateGroup('team');
      }
      for (var i = 1; i <= 4; i++) {
        final row = message(event(i == 4 ? 'bob' : 'alice', 'm$i'));
        await db.upsertMessage(row.copyWith(
          createdAtUnixMs: i,
          conversationId: i >= 3 ? 'team' : row.conversationId,
          isRead: false,
        ));
      }
      final preview = await db.getChatPage(peerKeyId: 'alice', limit: 2);
      final full = await db.getChatPageWithPending(peerKeyId: 'alice', limit: 2);
      final expected = state == 'none' ? [2, 3] : [1, 2];
      expect(preview.total, state == 'none' ? 3 : 2);
      expect(full.total, preview.total);
      expect(full.pendingCount, 0);
      expect(preview.messages.map((m) => m.createdAtUnixMs), expected);
      expect(full.messages.map((m) => m.createdAtUnixMs), expected);
      expect(full.messages.every((m) => !m.isRead), isTrue);
      if (state != 'none') {
        final group = await db.getChatPageWithPending(groupId: 'team', limit: 1);
        expect(group.total, 2);
        expect(group.messages.single.createdAtUnixMs, 4);
        expect(group.pendingCount, 0);
      }
    });
  }

  test('full page counts global sends and distinct live group controls', () async {
    for (final peer in ['alice', 'bob']) {
      final row = message(event(peer, 'send'), direction: 'outgoing');
      await db.upsertMessage(row.copyWith(deliveryStatus: AndroidDeliveryStatus.pending));
    }
    await db.upsertMessage(message(event('alice', 'incoming')).copyWith(
      deliveryStatus: AndroidDeliveryStatus.pending,
    ));
    await db.upsertMessage(message(event('bob', 'done'), direction: 'outgoing')
        .copyWith(deliveryStatus: AndroidDeliveryStatus.sent));

    final raw = await databaseFactoryFfi.openDatabase(
      p.join(directory.path, 'envelope_chat_secure.db'),
    );
    Future<void> child(
      String logical,
      int index, {
      String body = 'AQID',
      String kind = AndroidPendingEnvelopeKind.groupControl,
      String status = AndroidDeliveryStatus.pending,
    }) async {
      final row = AndroidPendingEnvelopeRecord(
        envelopeId: '$logical-$index',
        logicalMessageId: logical,
        logicalKind: kind,
        recipientKeyId: 'd$index',
        recipientDisplayName: 'Peer',
        recipientContactJson: '{}',
        envelopeBase64: body,
        createdAtUnixMs: 1,
        childIndex: index,
        childCount: 2,
        deliveryStatus: status,
      );
      await raw.insert('pending_envelopes', row.toJson());
    }

    await child('fanout', 0);
    await child('fanout', 1);
    await child('another', 0);
    await child('empty', 0, body: '');
    await child('done', 0, status: AndroidDeliveryStatus.sent);
    await child('chat', 0, kind: AndroidPendingEnvelopeKind.message);
    final page = await db.getChatPageWithPending(peerKeyId: 'empty', limit: 1);
    expect(page.total, 0);
    expect(page.messages, isEmpty);
    expect(await db.getPendingMessageCount(), 2);
    expect(await db.getPendingGroupControlCount(), 2);
    expect(page.pendingCount, 4);
  });

  test('transaction rechecks authorized peer, deletion and current remark', () async {
    final ev = event('peer', 'contact-check');
    final phases = <String>[];
    Future<bool> deliver() => db.commitMultiDeviceIncoming(
      opened: opened('first', 1, ev),
      envelopeBase64: 'AQID',
      message: message(ev),
      authorizedContact: mirrorPeer,
      onPhase: phases.add,
    );
    await db.queueMultiDeviceIncoming(
      envelopeId: 'first',
      senderKeyId: 'device-peer',
      envelopeBase64: 'AQID',
    );
    await db.upsertContact(mirrorPeer);
    await db.deleteMultiDeviceContact('peer', 'author');
    await expectLater(deliver(), throwsFormatException);
    expect(await db.getMessages(), isEmpty);
    expect(await db.relayHa.pendingResults(), isEmpty);
    await db.upsertContact(mirrorPeer.copyWith(
      contactJson: '{"key_id":"peer","display_name":"Peer","signing_public":"changed"}',
    ));
    await expectLater(deliver(), throwsStateError);
    expect(await db.pendingMultiDeviceIncoming(), hasLength(1));
    expect(await db.getMessages(), isEmpty);
    expect(await db.relayHa.pendingResults(), isEmpty);

    await db.upsertContact(mirrorPeer.copyWith(remark: '  Now  '));
    phases.clear();
    expect(await deliver(), isTrue);
    expect(phases, [
      'sql_tx_begin_ms',
      'sql_reads_ready_ms',
      'sql_business_ready_ms',
      'sql_delivery_ready_ms',
    ]);
    expect((await db.getMessages()).single.peerDisplayName, 'Now');
    expect((await db.relayHa.pendingResults()).single['outcome'], 'delivered');
    expect(await db.pendingMultiDeviceIncoming(), isEmpty);
  });

  test('previous receipt read cannot bypass a different binding or transaction', () async {
    final raw = await databaseFactoryFfi.openDatabase(
      p.join(directory.path, 'envelope_chat_secure.db'),
    );
    Future<RelayPriorOutcome> snapshot(Transaction txn, String id) async {
      final read = await AndroidRelayHaStore.readIncomingChecks(
        txn,
        senderKeyId: 'device-alice',
        recipientKeyId: 'local-device',
        envelopeId: id,
        addChecks: (_) {},
      );
      return read.outcome;
    }

    final stale = await raw.transaction((txn) => snapshot(txn, 'blocked'));
    await db.rejectMultiDeviceIncoming(
      {
        'envelope_id': 'blocked',
        'sender_key_id': 'device-alice',
        'envelope_b64': 'AQID',
      },
      'local-device',
      const AndroidMultiDeviceRejected('unknown_sender', 'unknown'),
    );
    final rejected = (await db.relayHa.nextResultBatch('local-device')).single;
    final descriptor = jsonDecode(rejected['descriptor_json'] as String);
    expect(descriptor['reason_code'], 'UNKNOWN_SENDER');
    descriptor['reason_code'] = 'unknown_sender';
    await raw.update('relay_ha_result_outbox',
        {'descriptor_json': jsonEncode(descriptor)},
        where: 'envelope_id = ?', whereArgs: ['blocked']);
    final repaired = (await db.relayHa.nextResultBatch('local-device')).single;
    expect(repaired['result_id'], rejected['result_id']);
    expect(repaired['descriptor_json'], rejected['descriptor_json']);
    await raw.transaction((txn) async {
      final other = await snapshot(txn, 'other');
      for (final prior in [stale, other]) {
        await expectLater(
          AndroidRelayHaStore.recordOutcomeInTransaction(
            txn,
            senderKeyId: 'device-alice',
            recipientKeyId: 'local-device',
            envelopeId: 'blocked',
            envelopeBase64: 'AQID',
            receivedAt: 1,
            priorOutcome: prior,
            onPreviouslyRejected: () => throw StateError('already rejected'),
          ),
          throwsStateError,
        );
      }
    });
    expect((await db.relayHa.pendingResults()).single['outcome'], 'rejected');
  });

  test('batched receipt advances deferred outcome exactly once on retry', () async {
    final raw = await databaseFactoryFfi.openDatabase(
      p.join(directory.path, 'envelope_chat_secure.db'),
    );
    await raw.transaction((txn) => AndroidRelayHaStore.recordOutcomeInTransaction(
      txn,
      senderKeyId: 'device-alice',
      recipientKeyId: 'local-device',
      envelopeId: 'deferred',
      envelopeBase64: 'AQID',
      receivedAt: 1,
      outcome: 'deferred',
    ));
    final ev = event('alice', 'id');
    await db.queueMultiDeviceIncoming(
      envelopeId: 'deferred',
      senderKeyId: 'device-alice',
      envelopeBase64: 'AQID',
      notAfter: DateTime.now().millisecondsSinceEpoch + 60000,
    );
    expect(await commit('deferred', 1, ev), isTrue);
    expect(await commit('deferred', 1, ev), isFalse);
    final receipt = (await db.relayHa.pendingResults()).single;
    expect(receipt['outcome'], 'delivered');
    expect(receipt['result_sequence'], '2');
    expect(await db.getMessages(), hasLength(1));
  });

  test('single chat batch stamps the receipt after the business inserts', () async {
    final ev = event('alice', 'new');
    final phases = <String, int>{};
    final deadline = DateTime.now().millisecondsSinceEpoch + 60000;
    await db.queueMultiDeviceIncoming(
      envelopeId: 'first',
      senderKeyId: 'device-alice',
      envelopeBase64: 'AQID',
      notAfter: deadline,
    );
    await db.commitMultiDeviceIncoming(
      opened: opened('first', 1, ev),
      envelopeBase64: 'AQID',
      message: message(ev),
      onPhase: (phase) {
        if (phase == 'sql_combined_begin_ms') {
          sleep(const Duration(milliseconds: 15));
        }
        phases[phase] = DateTime.now().millisecondsSinceEpoch;
      },
    );
    expect(phases.keys, [
      'sql_tx_begin_ms',
      'sql_reads_ready_ms',
      'sql_combined_begin_ms',
      'sql_delivery_ready_ms',
    ]);
    final row = (await db.relayHa.pendingResults()).single;
    final descriptor = multiDeviceMap(jsonDecode(row['descriptor_json'] as String));
    final receivedAt = int.parse(descriptor['received_at'] as String);
    expect(receivedAt, greaterThanOrEqualTo(phases['sql_combined_begin_ms']!));
    expect(receivedAt, lessThanOrEqualTo(phases['sql_delivery_ready_ms']!));
    expect(receivedAt, lessThan(deadline));
    expect(descriptor['outcome'], 'delivered');
    expect(descriptor['result_sequence'], '1');
    expect(descriptor['result_id'], row['result_id']);
    expect(row['signed_result_json'], isNull);
    expect(await db.getMessages(), hasLength(1));
    expect(await db.pendingMultiDeviceIncoming(), isEmpty);
    expect(await commit('first', 1, ev), isFalse);
    expect((await db.relayHa.pendingResults()).single, row);
  });

  test('crossing the deadline after executing the batch rolls back the envelope', () async {
    final ev = event('alice', 'deadline');
    final deadline = DateTime.now().millisecondsSinceEpoch + 500;
    await db.queueMultiDeviceIncoming(
      envelopeId: 'late',
      senderKeyId: 'device-alice',
      envelopeBase64: 'AQID',
      notAfter: deadline,
    );
    var executed = false;
    await expectLater(
      db.commitMultiDeviceIncoming(
        opened: opened('late', 1, ev),
        envelopeBase64: 'AQID',
        message: message(ev),
        onPhase: (phase) {
          if (phase != 'sql_delivery_ready_ms') return;
          executed = true;
          final remaining = deadline - DateTime.now().millisecondsSinceEpoch;
          if (remaining >= 0) sleep(Duration(milliseconds: remaining + 2));
        },
      ),
      throwsA(isA<AndroidMultiDeviceRejected>().having(
        (e) => e.reasonCode, 'reason', 'expired',
      )),
    );
    expect(executed, isTrue);
    expect(await db.pendingMultiDeviceIncoming(), hasLength(1));
    expect(await db.relayHa.pendingResults(), isEmpty);
    expect(await db.getMessages(), isEmpty);
    expect(await commit('other', 1, ev), isTrue);
  });

  test('failure in final batch rolls back receipt, message and both replay keys', () async {
    final raw = await databaseFactoryFfi.openDatabase(
      p.join(directory.path, 'envelope_chat_secure.db'),
    );
    await db.queueMultiDeviceIncoming(
      envelopeId: 'first',
      senderKeyId: 'device-alice',
      envelopeBase64: 'AQID',
      notAfter: DateTime.now().millisecondsSinceEpoch + 60000,
    );
    await raw.execute('''
      CREATE TRIGGER fail_cleanup BEFORE DELETE ON metadata
      WHEN OLD.key LIKE 'multi-device-inbox:%'
      BEGIN SELECT RAISE(ABORT, 'injected'); END
    ''');
    final ev = event('alice', 'id');
    await expectLater(commit('first', 7, ev), throwsA(isA<DatabaseException>()));
    expect(await db.pendingMultiDeviceIncoming(), hasLength(1));
    expect(await db.relayHa.pendingResults(), isEmpty);
    expect(await db.getMessages(), isEmpty);
    await raw.execute('DROP TRIGGER fail_cleanup');
    expect(await commit('retry', 7, ev), isTrue);
    expect(await commit('first', 8, ev), isFalse);
    expect(await db.pendingMultiDeviceIncoming(), isEmpty);
    expect(await db.getMessages(), hasLength(1));
    expect(await db.relayHa.pendingResults(), hasLength(2));
  });

  test('concurrent counter reservations do not overlap or wrap', () async {
    final first = await db.getNextMessageCounter();
    final reservations = await Future.wait(
      List.generate(12, (_) => db.reserveMessageCounter(3)),
    );
    expect(reservations.toSet(), {
      for (var i = 0; i < 12; i++) androidAdvanceMessageCounter(first, 3 * i),
    });
    final next = androidAdvanceMessageCounter(first, 36);
    expect(await db.getNextMessageCounter(), next);
    await expectLater(
      db.reserveMessageCounter(androidMaximumMessageCounterSequence),
      throwsStateError,
    );
    expect(await db.getNextMessageCounter(), next);
    expect(
      () => androidAdvanceMessageCounter(androidMaximumMessageCounter),
      throwsStateError,
    );
  });

  test(
    'same transport ID from different senders and rejected replay',
    () async {
      for (final name in ['alice', 'bob']) {
        await db.queueMultiDeviceIncoming(
          envelopeId: 'shared',
          senderKeyId: 'device-$name',
          envelopeBase64: 'AQID',
        );
      }
      final inbox = await db.pendingMultiDeviceIncoming();
      expect(inbox, hasLength(2));
      await db.rejectMultiDeviceIncoming(
        inbox.singleWhere((r) => r['sender_key_id'] == 'device-bob'),
        'local-device',
        const AndroidMultiDeviceRejected('unknown_sender', 'unknown'),
      );
      expect(
        (await db.pendingMultiDeviceIncoming()).single['sender_key_id'],
        'device-alice',
      );
      await expectLater(
        commit('shared', 1, event('bob', 'id')),
        throwsA(isA<AndroidMultiDeviceRejected>().having(
          (e) => e.reasonCode, 'reasonCode', 'previously_rejected',
        )),
      );
      expect(await db.getMessages(), isEmpty);
      await commit('shared', 1, event('alice', 'id'));
      expect((await db.getMessages()).single.peerKeyId, 'alice');
      expect(await db.pendingMultiDeviceIncoming(), isEmpty);
      // An aborted delivery must not have consumed Bob's counter or logical ID.
      expect(await commit('other', 1, event('bob', 'id')), isTrue);
    },
  );

  test('receipt hash conflict rolls back all effects of the second event', () async {
    await commit('shared', 1, event('alice', 'original'));
    final second = event('alice', 'second');
    await expectLater(
      db.commitMultiDeviceIncoming(
        opened: opened('shared', 2, second),
        envelopeBase64: 'BAUG',
        message: message(second),
      ),
      throwsFormatException,
    );
    expect((await db.getMessages()).length, 1);
    expect(await commit('other', 2, second), isTrue);
    expect((await db.relayHa.pendingResults()).length, 2);
  });

  test(
    'expired queued ciphertext is quarantined without signing late delivery',
    () async {
      await db.queueMultiDeviceIncoming(
        envelopeId: 'late',
        senderKeyId: 'device-alice',
        envelopeBase64: 'AQID',
        notAfter: 1,
      );
      await expectLater(
        commit('late', 1, event('alice', 'id')),
        throwsA(isA<AndroidMultiDeviceRejected>()),
      );
      final stats = await db.processMultiDeviceInbox(
        recipientKeyId: 'local-device',
        importEnvelope: (_, _) async =>
            fail('Expired payload should not be opened'),
      );
      expect(stats['quarantined'], 1);
      expect(await db.pendingMultiDeviceIncoming(), isEmpty);
      expect(await db.relayHa.pendingResults(), isEmpty);
      expect(await db.getMessages(), isEmpty);
    },
  );

  test(
    'mirror contact never competes with first authoritative snapshot',
    () async {
      await db.commitMultiDeviceIncoming(
        opened: opened('mirror', 8, event('local', 'mirror-first')),
        envelopeBase64: 'AQID',
        provisionalContact: mirrorPeer,
      );
      expect(await db.getContact('peer'), isNotNull);
      expect(await db.multiDeviceContactSnapshot('A'), isEmpty);
      await applyContact('actual', contact(1, 'W', 'work'));
      expect((await db.getContact('peer'))!.remark, 'work');
      expect(await db.pendingContactSync(), isNull);
    },
  );

  test(
    'self is rejected locally and skipped in incoming and outgoing snapshots',
    () async {
      expect(
        () => requireMultiDevicePeer('local', 'local'),
        throwsFormatException,
      );
      requireMultiDevicePeer('local', 'peer');
      final entries = [
        {
          ...contact(5, 'A', 'self'),
          'contact': {'key_id': 'local', 'display_name': 'Me'},
        },
        contact(1, 'A', 'Work'),
      ];
      final sync = {
        ...event('local', 'snapshot'),
        'event_kind': 'contact_sync',
        'conversation_id': 'local',
        'payload': {'contacts': entries},
      };
      validateMultiDeviceApplicationEvent(
        sync,
        'local',
        authorizedContactAuthors: {'A'},
      );
      await db.commitMultiDeviceIncoming(
        opened: opened('sync', 1, sync),
        envelopeBase64: 'AQID',
        contacts: entries,
      );
      expect(await db.getContact('local'), isNull);
      expect((await db.getContact('peer'))!.remark, 'Work');
      await db.upsertContact(
        const AndroidContactRecord(
          keyId: 'local',
          displayName: 'Me',
          contactJson: '{"key_id":"local","display_name":"Me"}',
        ),
        authorDeviceId: 'A',
      );
      final outgoing = await db.multiDeviceContactSnapshot(
        'A',
        localAccountId: 'local',
      );
      expect(multiDeviceMap(outgoing.single['contact'])['key_id'], 'peer');
    },
  );

  test('contact and revision commit together, sync marker survives stale completions', () async {
    final raw = await databaseFactoryFfi.openDatabase(
      p.join(directory.path, 'envelope_chat_secure.db'),
    );
    await raw.execute('''
      CREATE TRIGGER fail_touch BEFORE INSERT ON metadata
      WHEN NEW.key = 'multi-device-contact-dirty'
      BEGIN SELECT RAISE(ABORT, 'injected'); END
    ''');
    const peer = AndroidContactRecord(
      keyId: 'peer',
      displayName: 'Peer',
      contactJson: '{"key_id":"peer","display_name":"Peer"}',
    );
    await expectLater(
      db.upsertContact(peer, authorDeviceId: 'A'),
      throwsA(isA<DatabaseException>()),
    );
    expect(await db.getContact('peer'), isNull);
    await raw.execute('DROP TRIGGER fail_touch');
    await db.upsertContact(peer, authorDeviceId: 'A');
    final prior = (await db.pendingContactSync())!;
    await db.deleteMultiDeviceContact('peer', 'A');
    await db.close();
    await db.init('test-only-unencrypted');
    final stamp = (await db.pendingContactSync())!;
    expect(stamp, isNot(prior));
    await db.finishContactSyncWithoutPeers(prior);
    expect(await db.pendingContactSync(), stamp);
    await db.stageMultiDeviceOutgoing(
      message: null,
      event: {...event('local', 'edit'), 'event_kind': 'contact_sync'},
      contactSyncStamp: stamp,
      envelopes: [intent('sync')],
    );
    expect(await db.pendingContactSync(), isNull);
    expect((await db.relayHa.pendingOutgoing()).single['envelope_id'], 'sync');
  });

  test(
    'new sends skip status and a full retry page, retaining retry order',
    () async {
      await db.relayHa.stageOutgoing([
        for (var i = 0; i < 100; i++) intent('old-$i', expiry: 10),
        intent('new-a', logical: 'new'),
        intent('new-b', logical: 'new', recipient: 'third-device'),
      ]);
      final outbox = AndroidMultiDeviceOutbox();
      final submissions = <String>[];
      final checks = <List<String>>[];
      Future<void> run({String? fresh}) => outbox.sync(
        db: db,
        senderKeyId: 'local-device',
        justStagedLogicalId: fresh,
        clock: () => 100,
        authorizeRetry: (_) async => true,
        checkStatus: (ids) async => checks.add(ids),
        submit: (row) async => submissions.add(row['envelope_id'] as String),
        report: (_, _) => fail('unexpected retry'),
      );
      await run(fresh: 'new');
      expect(checks, isEmpty);
      expect(submissions, unorderedEquals(['new-a', 'new-b']));
      await run();
      expect(checks.single.first, 'old-0');
      expect(checks.single.length, 100);
      expect(submissions.length, 2);
      await run();
      expect(checks.last, ['new-a', 'new-b']);
    },
  );

  test(
    'device proof metadata and fanout roll back together on missing recipient',
    () async {
      final sent = {...event('local', 'all-targets'), 'recipient_account_id': 'peer'};
      final targets = [
        intent('e1', recipient: 'd1', logical: 'local:all-targets'),
        intent('e2', recipient: 'd2', logical: 'local:all-targets'),
      ];
      final owners = {'d1': (account: 'peer', binding: '["peer","d1","device",1]', contact: '{"key_id":"d1"}')};
      Future<void> stage() => db.stageMultiDeviceOutgoing(
        message: message(sent, direction: 'outgoing'),
        event: sent,
        recipients: owners,
        envelopes: targets,
      );
      await expectLater(stage(), throwsStateError);
      expect(await db.relayHa.pendingOutgoing(), isEmpty);
      expect(await db.relayHa.recipientContact('d1'), isNull);
      expect(await db.getMessages(), isEmpty);
      owners['d2'] = (account: 'peer', binding: '["peer","d2","device",1]', contact: '{"key_id":"d2"}');
      await stage();
      expect(
        (await db.relayHa.pendingOutgoing(includeExpired: true)).length,
        2,
      );
      expect(await db.relayHa.recipientContact('d1'), '{"key_id":"d1"}');
      expect(await db.relayHa.recipientContact('d2'), '{"key_id":"d2"}');
      expect((await db.getMessages()).length, 1);
    },
  );

  test('a later fanout cannot rebind the owner of an outstanding proof key', () async {
    final original = intent('first', logical: 'local:first');
    await db.stageMultiDeviceOutgoing(
      message: null,
      event: {...event('local', 'first'), 'recipient_account_id': 'peer'},
      recipients: {
        'other-device': (account: 'peer', binding: '["peer","other-device","device",1]', contact: '{"key_id":"other-device"}'),
      },
      envelopes: [original],
    );
    await db.close();
    await db.init('test-only-unencrypted');
    await expectLater(
      db.stageMultiDeviceOutgoing(
        message: null,
        event: event('local', 'later'),
        recipients: {
          'new-device': (account: 'local', binding: '["local","new-device","device",1]', contact: '{"key_id":"new-device"}'),
          'other-device': (account: 'local', binding: '["local","other-device","device",1]', contact: '{"key_id":"other-device"}'),
        },
        envelopes: [
          intent('extra', logical: 'local:later', recipient: 'new-device'),
          intent('later', logical: 'local:later'),
        ],
      ),
      throwsStateError,
    );
    expect(await db.relayHa.recipientContact('new-device'), isNull);
    await expectLater(
      db.stageMultiDeviceOutgoing(
        message: null,
        event: {...event('local', 'later'), 'recipient_account_id': 'peer'},
        recipients: {
          'other-device': (
            account: 'peer', binding: '["peer","other-device","device",2]', contact: '{"key_id":"other-device"}',
          ),
        },
        envelopes: [intent('changed', logical: 'local:later')],
      ),
      throwsStateError,
    );
    final kept = await db.multiDeviceRecipient('other-device');
    expect(kept?.account, 'peer');
    expect(kept?.binding, '["peer","other-device","device",1]');
    expect((await db.relayHa.pendingOutgoing()).single['envelope_id'], 'first');
  });

  test('an unrelated device proof contact is rejected before staging', () async {
    await expectLater(
      db.stageMultiDeviceOutgoing(
        message: null,
        event: {...event('local', 'wrong'), 'recipient_account_id': 'peer'},
        recipients: {
          'other-device': (account: 'peer', binding: '["peer","new-device","device",1]', contact: '{"key_id":"new-device"}'),
        },
        envelopes: [intent('wrong', logical: 'local:wrong')],
      ),
      throwsStateError,
    );
    expect(await db.relayHa.pendingOutgoing(), isEmpty);
    expect(await db.relayHa.recipientContact('other-device'), isNull);
  });

  test('retry isolates a revoked device and rechecks concurrent receipts', () async {
    final revoked = intent('old', recipient: 'gone');
    final acked = intent('acked', recipient: 'acked-device');
    final expired = intent('expired', recipient: 'late-device', expiry: 150);
    final current = intent('active', recipient: 'current');
    await db.relayHa.stageOutgoing([revoked, acked, expired, current]);
    await db.close();
    await db.init('test-only-unencrypted');
    final sent = <Map<String, Object?>>[];
    final failures = <String>[];
    var now = 100;
    await AndroidMultiDeviceOutbox().sync(
      db: db,
      senderKeyId: 'local-device',
      checkStatus: (ids) async => expect(ids, ['old', 'acked', 'expired', 'active']),
      authorizeRetry: (id) async {
        if (id == 'gone') return false;
        if (id == 'acked-device') await deliver(acked);
        if (id == 'late-device') now = 200;
        return true;
      },
      clock: () => now,
      submit: (row) async => sent.add(row),
      report: (id, error) => failures.add('$id:${error.code}'),
    );
    expect(failures, ['old:INACTIVE_RECIPIENT']);
    final actual = sent.single;
    for (final key in [
      'sender_key_id', 'recipient_key_id', 'envelope_id', 'envelope_sha256',
      'envelope_b64', 'operation_id', 'not_after', 'logical_message_id',
    ]) {
      expect(actual[key], current.toRow()[key]);
    }
    final retry = await db.relayHa.outgoingRetry(revoked.toRow());
    expect(retry?['blocked'], isFalse);
    expect(retry?['next_attempt_at'], greaterThan(200));
    final retained = await db.relayHa.outgoing(
      senderKeyId: 'local-device', recipientKeyId: 'gone', envelopeId: 'old',
    );
    expect(retained?['envelope_b64'], revoked.toRow()['envelope_b64']);
    expect(retained?['delivery_state'], 'pending');
    await deliver(revoked);
    expect((await db.relayHa.pendingOutgoing(includeExpired: true))
        .map((row) => row['envelope_id']), ['expired', 'active']);
  });

  group('fresh outbox reads', () {
    late Database raw;
    late _FreshSql sql;
    late List<Map<String, Object?>> sent;

    setUp(() async {
      raw = await databaseFactoryFfi.openDatabase(
        p.join(directory.path, 'envelope_chat_secure.db'),
        options: OpenDatabaseOptions(singleInstance: false),
      );
      addTearDown(() async {
        if (raw.isOpen) await raw.close();
      });
      sql = _FreshSql(raw);
      sent = [];
    });

    Future<bool> run({int now = 100}) => AndroidMultiDeviceOutbox().sync(
      db: _FreshDb(sql),
      senderKeyId: 'local-device',
      justStagedLogicalId: 'fresh',
      clock: () => now,
      authorizeRetry: (_) async => true,
      checkStatus: (_) async => fail('fresh send checked status'),
      submit: (row) async => sent.add(row),
      report: (_, _) => fail('read errors must not be HTTP retries'),
    );

    Future<void> setRetry(
      String id,
      Object? value, {
      String sender = 'local-device',
      String recipient = 'other-device',
    }) async {
      await raw.insert('metadata', {
        'key': 'relay_ha_retry:${jsonEncode([sender, recipient, id])}',
        'value': value,
      });
    }

    test('one listing and one read per child, exact keys and row shape', () async {
      final rows = [
        for (var i = 0; i < 3; i++)
          intent('e$i', recipient: 'r$i', logical: 'fresh'),
      ];
      await db.relayHa.stageOutgoing(rows);
      await setRetry('e0', null, sender: 'someone-else', recipient: 'r0');
      await setRetry('e0', '{', recipient: 'r1');
      await setRetry('wrong-id', '[]', recipient: 'r0');
      final expected = await db.relayHa.pendingOutgoing();
      expect(await run(), isTrue);
      expect(sql.queries, 1);
      expect(sql.joins, 3);
      expect(sent, unorderedEquals(expected));
    });

    test('blocked and not-yet-due children stay unsent until eligible', () async {
      final blocked = intent('blocked', logical: 'fresh');
      final waiting = intent('waiting', logical: 'fresh');
      await db.relayHa.stageOutgoing([blocked, waiting]);
      for (final child in [blocked, waiting]) {
        await db.relayHa.recordOutgoingFailure(
          child.toRow(),
          code: 'TEST',
          retryable: child == waiting,
          now: 100,
          jitter: 0.5,
        );
      }
      final before = await db.relayHa.outgoingRetry(waiting.toRow());
      expect(before!['next_attempt_at'], 1100);
      await run(now: 1099);
      expect(sent, isEmpty);
      expect(await db.relayHa.outgoingRetry(waiting.toRow()), before);
      await run(now: 1100);
      expect(sent.single['envelope_id'], 'waiting');
      expect(sql.queries, 2);
      expect(sql.joins, 4);
    });

    test('eligibility is rechecked before decoding a retry', () async {
      final stored = intent('stored', logical: 'fresh');
      final terminal = intent('terminal', logical: 'fresh');
      final expired = intent('expired', logical: 'fresh', expiry: 100);
      final gone = intent('gone', logical: 'fresh');
      final rows = [stored, terminal, expired, gone];
      await db.relayHa.stageOutgoing(rows);
      sql.afterListing = () async {
        await replicate(stored);
        await replicate(terminal);
        await deliver(terminal);
        await raw.delete(
          'relay_ha_outbox',
          where: 'envelope_id = ?',
          whereArgs: ['gone'],
        );
        for (final child in rows) {
          await setRetry(child.envelopeId, '{');
        }
      };
      expect(await run(), isTrue);
      expect(sent, isEmpty);
      expect(sql.queries, 1);
      expect(sql.joins, 4);
    });

    test('blocked short-circuits an invalid next-attempt field', () async {
      await db.relayHa.stageOutgoing([intent('stop', logical: 'fresh')]);
      await setRetry('stop', '{"blocked":true,"next_attempt_at":"bad"}');
      expect(await run(), isTrue);
      expect(sent, isEmpty);
    });

    for (final invalid in <String?>[
      null,
      '{',
      'null',
      '[]',
      '{}',
      '{"blocked":"false","next_attempt_at":10}',
      '{"blocked":false,"next_attempt_at":"bad"}',
    ]) {
      test('existing corrupt retry (${invalid ?? "SQL NULL"}) fails closed', () async {
        await db.relayHa.stageOutgoing([intent('bad', logical: 'fresh')]);
        await setRetry('bad', invalid);
        await expectLater(run(), throwsFormatException);
        expect(sent, isEmpty);
        expect(sql.queries, 1);
        expect(sql.joins, 1);
        expect(await db.relayHa.pendingOutgoing(), hasLength(1));
      });
    }

    test('a failed read after listing cannot dispatch or start another wave', () async {
      await db.relayHa.stageOutgoing([
        for (var i = 0; i < 4; i++)
          intent('e$i', recipient: 'r$i', logical: 'fresh'),
      ]);
      sql.afterListing = raw.close;
      await expectLater(
        run(),
        throwsA(anyOf(isA<DatabaseException>(), isA<StateError>())),
      );
      expect(sent, isEmpty);
      expect(sql.queries, 1);
      expect(sql.joins, 3);
    });
  });

  test(
    'fresh fanout bounds concurrency and stops subsequent waves on throttle',
    () async {
      await db.relayHa.stageOutgoing([
        for (var i = 0; i < 7; i++)
          intent('e$i', recipient: 'd$i', logical: 'fresh'),
      ]);
      var active = 0;
      var high = 0;
      var submissions = 0;
      final outbox = AndroidMultiDeviceOutbox();
      await expectLater(
        outbox.sync(
          db: db,
          senderKeyId: 'local-device',
          justStagedLogicalId: 'fresh',
          clock: () => 100,
          authorizeRetry: (_) async => true,
          checkStatus: (_) async => fail('fresh sends do not query status'),
          submit: (_) async {
            final first = submissions++ == 0;
            active++;
            if (high < active) high = active;
            await Future<void>.delayed(const Duration(milliseconds: 30));
            active--;
            if (first) throw const RelayHaException('RATE_LIMITED');
          },
          report: (_, error) => expect(error.code, 'RATE_LIMITED'),
        ),
        throwsA(isA<RelayHaException>()),
      );
      expect(high, inInclusiveRange(1, 3));
      expect(submissions, 3);
      expect(active, 0);
      expect(
        (await db.relayHa.pendingOutgoing(includeExpired: true)).length,
        7,
      );
    },
  );

  test(
    'outbox rotates after 100 and skips expired, blocked and backoff rows',
    () async {
      await db.relayHa.stageOutgoing([
        for (var i = 0; i < 100; i++) intent('old-$i', expiry: 10),
        for (final id in ['blocked', 'later', 'bad', 'good']) intent(id),
      ]);
      for (final id in ['blocked', 'later']) {
        await db.relayHa.recordOutgoingFailure(
          intent(id).toRow(),
          code: 'TEST',
          retryable: id == 'later',
          now: 100,
        );
      }
      final batches = <int>[];
      final submitted = <String>[];
      final errors = <String>[];
      final outbox = AndroidMultiDeviceOutbox();
      for (var i = 0; i < 2; i++) {
        await outbox.sync(
          db: db,
          senderKeyId: 'local-device',
          clock: () => 101,
          authorizeRetry: (_) async => true,
          checkStatus: (ids) async => batches.add(ids.length),
          submit: (row) async {
            submitted.add(row['envelope_id'] as String);
            if (submitted.last == 'bad') {
              throw const RelayHaException('AUTH_FAILED');
            }
          },
          report: (id, _) => errors.add(id),
        );
      }
      expect(batches, [100, 4]);
      expect(errors, ['bad']);
      expect(submitted, ['bad', 'good']);
    },
  );

  test('one foreground deferral preserves every old proof and the next page',
      () async {
    final original = [for (var i = 0; i < 105; i++) intent('old-$i')];
    await db.relayHa.stageOutgoing(original);
    for (final row in original) {
      await replicate(row);
    }
    final outbox = AndroidMultiDeviceOutbox();
    final pages = <List<String>>[];
    final sent = <String>[];
    var yields = 0;
    Future<bool> pass({String? fresh}) => outbox.sync(
      db: db,
      senderKeyId: 'local-device',
      justStagedLogicalId: fresh,
      clock: () => 100,
      deferForForeground: () {
        yields++;
        return true;
      },
      authorizeRetry: (_) async => true,
      checkStatus: (ids) async {
        pages.add(ids);
        if (pages.length == 1) {
          await replicate(original.first);
          await deliver(original.first);
        }
      },
      submit: (row) async {
        final id = row['envelope_id'] as String;
        sent.add(id);
        await replicate(intent(id, logical: 'fresh'));
      },
      report: (_, _) => fail('unexpected retry'),
    );
    expect(await pass(), isFalse);
    expect(pages, isEmpty);
    final fresh = intent('new', logical: 'fresh');
    await db.relayHa.stageOutgoing([fresh]);
    expect(await pass(fresh: 'fresh'), isTrue);
    expect(sent, ['new']);
    expect(pages, isEmpty);
    expect(await pass(), isTrue);
    expect(pages.single, [for (var i = 0; i < 100; i++) 'old-$i']);
    // Removing an earlier terminal row and admitting more work must neither
    // shift the remaining page nor prevent a wrap under continuous arrivals.
    final arrivals = [for (var i = 0; i < 105; i++) intent('arriving-$i')];
    await db.relayHa.stageOutgoing(arrivals);
    for (final row in arrivals) {
      await replicate(row);
    }
    expect(await pass(), isFalse);
    expect(await pass(), isTrue);
    expect(pages.last, [for (var i = 100; i < 105; i++) 'old-$i', 'new']);
    for (var i = 0; i < 3; i++) {
      expect(await pass(), isFalse);
      expect(await pass(), isTrue);
    }
    expect(yields, 5);
    final nextRound = pages.skip(2).expand((page) => page);
    expect(nextRound, [
      for (var i = 1; i < 105; i++) 'old-$i',
      'new',
      for (var i = 0; i < 105; i++) 'arriving-$i',
    ]);
    expect(sent, ['new']);
  });

  test('replicated backlog never hides fresh retries, revocation or delivery',
      () async {
    final old = [for (var i = 0; i < 100; i++) intent('old-$i')];
    await db.relayHa.stageOutgoing([
      ...old,
      intent('revoked'),
      intent('retry'),
      intent('already-stored'),
    ]);
    for (final row in old) {
      await replicate(row);
    }
    final pages = <List<String>>[];
    final sent = <String>[];
    final failed = <String>[];
    final outbox = AndroidMultiDeviceOutbox();
    Future<bool> pass() => outbox.sync(
      db: db,
      senderKeyId: 'local-device',
      clock: () => 100,
      deferForForeground: () => fail('cannot defer an unreplicated retry'),
      authorizeRetry: (_) async => true,
      checkStatus: (ids) async {
        pages.add(ids);
        if (pages.length == 1) {
          await deliver(old.first);
          await replicate(intent('already-stored'));
        }
      },
      submit: (row) async {
        final id = row['envelope_id'] as String;
        sent.add(id);
        if (id == 'revoked') {
          await db.relayHa.recordOutgoingFailure(
            row,
            code: 'AUTH_FAILED',
            retryable: false,
            now: 100,
          );
          throw const RelayHaException('AUTH_FAILED');
        }
        await replicate(intent(id));
      },
      report: (id, error) => failed.add('$id:${error.code}'),
    );
    await pass();
    expect(pages.single.length, 100);
    expect(pages.single.take(3), ['revoked', 'retry', 'already-stored']);
    await pass();
    expect(pages.last, ['revoked', 'old-97', 'old-98', 'old-99']);
    expect(sent, ['revoked', 'retry']);
    expect(failed, ['revoked:AUTH_FAILED']);
  });

  test('both busy queues drain a snapshot under continuous arrivals', () async {
    final old = [for (var i = 0; i < 120; i++) intent('old-$i')];
    await db.relayHa.stageOutgoing([
      ...old,
      for (var i = 0; i < 120; i++) intent('retry-$i', expiry: 10),
    ]);
    for (final row in old) {
      await replicate(row);
    }
    final seen = <String>[];
    final outbox = AndroidMultiDeviceOutbox();
    for (var i = 0; i < 3; i++) {
      await outbox.sync(
        db: db,
        senderKeyId: 'local-device',
        clock: () => 100,
        authorizeRetry: (_) async => true,
        checkStatus: (ids) async {
          expect(ids.length, lessThanOrEqualTo(100));
          seen.addAll(ids);
        },
        submit: (_) async => fail('expired or replicated'),
        report: (_, _) => fail('unexpected retry'),
      );
      await db.relayHa.stageOutgoing([
        for (var j = 0; j < 100; j++) intent('new-$i-$j', expiry: 10),
      ]);
    }
    expect(seen, unorderedEquals([
      for (var i = 0; i < 120; i++) 'old-$i',
      for (var i = 0; i < 120; i++) 'retry-$i',
    ]));
  });

  test(
    'peer rejection or expiry is terminal even if an own mirror is delivered',
    () async {
      for (final outcome in ['rejected', 'expired', 'mixed']) {
        final ev = event('peer', outcome);
        final logical = 'peer:$outcome';
        final target = intent(outcome, logical: logical);
        final other = intent(
          'rejected-$outcome',
          logical: logical,
          recipient: 'second-peer',
        );
        final mirror = intent(
          'mirror-$outcome',
          logical: logical,
          recipient: 'mirror',
        );
        await db.rememberMultiDeviceRecipientAccount('other-device', 'peer');
        await db.rememberMultiDeviceRecipientAccount('second-peer', 'peer');
        await db.rememberMultiDeviceRecipientAccount('mirror', 'local');
        final children = [target, if (outcome == 'mixed') other, mirror];
        await db.stageMultiDeviceOutgoing(
          event: ev,
          message: message(ev, direction: 'outgoing'),
          envelopes: children,
        );
        Future<Map<String, Object?>> verified(String raw) async =>
            multiDeviceMap(jsonDecode(raw));
        await AndroidMultiDeviceOutbox().sync(
          db: db,
          senderKeyId: 'local-device',
          clock: () => 100,
          authorizeRetry: (_) async => true,
          checkStatus: (ids) async {
            for (final row in children) {
              if (!ids.contains(row.envelopeId)) continue;
              if (row == target && outcome != 'rejected') {
                await db.relayHa.applyStorageEvidence(
                  jsonEncode({
                    ...row.toRow(),
                    'protocol_version': 2,
                    'storage_state': 'staged_single',
                    'delivery_state': 'expired',
                    'not_after': '10000',
                    'expiry_evidence': {
                      'expected_object_version': '0',
                      'expired_at': '10000',
                    },
                  }),
                  verify: verified,
                );
              } else {
                await db.relayHa.applyRecipientResult(
                  jsonEncode({
                    ...row.toRow(),
                    'version': 2,
                    'result_id': 'result-${row.envelopeId}',
                    'result_sequence': '1',
                    'received_at': '100',
                    'outcome': row == mirror ? 'delivered' : 'rejected',
                  }),
                  verify: verified,
                );
              }
            }
          },
          submit: (_) async => fail('Terminal intents must never be submitted'),
          report: (_, _) => fail('unexpected retry'),
        );
        expect(
          (await db.getMessage(logical))!.deliveryStatus,
          outcome == 'mixed' ? 'expired' : outcome,
        );
      }
    },
  );

  test('two verified accounts sharing a wire logical ID both commit; own mirror deduplicates', () async {
    final alice = event('alice', 'same-id');
    final bob = event('bob', 'same-id');
    expect(await commit('a1', 1, alice), true);
    expect(await commit('b1', 1, bob), true);
    expect(await commit('a2', 2, alice), false);
    expect((await db.getMessages()).length, 2);
    expect((await db.relayHa.pendingResults()).length, 3);
    final self = event('local', 'outgoing');
    await db.addMessage(message(self, direction: 'outgoing'));
    expect(await commit('mirror', 3, self, direction: 'outgoing'), true);
    expect(
      (await db.getMessages())
          .where((m) => m.envelopeId == 'local:outgoing')
          .single
          .direction,
      'outgoing',
    );
  });

  test(
    'counter and logical content conflicts roll back without Delivered',
    () async {
      final ev = event('alice', 'id');
      await commit('original', 1, ev);
      await expectLater(
        commit('counter-reuse', 1, event('alice', 'other')),
        throwsA(isA<AndroidMultiDeviceRejected>()),
      );
      await expectLater(
        commit('logical-conflict', 2, event('alice', 'id', text: 'changed')),
        throwsA(isA<AndroidMultiDeviceRejected>()),
      );
      expect((await db.getMessages()).single.text, 'hello');
      expect((await db.relayHa.pendingResults()).length, 1);
    },
  );

  test('durable fanout and message survive reopen; raw inbox survives before business commit', () async {
    final ev = event('local', 'sent');
    await db.stageMultiDeviceOutgoing(
      message: message(ev, direction: 'outgoing'),
      event: ev,
      envelopes: [
        for (final recipient in ['peer-a', 'peer-w', 'own-w'])
          RelayOutgoingEnvelope(
            clusterId: 'cluster',
            senderKeyId: 'local-device',
            recipientKeyId: recipient,
            envelopeId: recipient,
            operationId: 'send-$recipient',
            logicalMessageId: 'local:sent',
            envelopeBase64: 'AQID',
            createdAt: 1,
            notAfter: 10000,
          ),
      ],
    );
    await db.queueMultiDeviceIncoming(
      envelopeId: 'raw',
      senderKeyId: 'device-alice',
      envelopeBase64: 'AQID',
    );
    await db.close();
    db = AndroidDbStore.forTesting(
      databaseFactory: databaseFactoryFfi,
      databaseDirectory: directory.path,
    );
    await db.init('test-only-unencrypted');
    expect((await db.relayHa.pendingOutgoing(includeExpired: true)).length, 3);
    expect((await db.getMessages()).single.direction, 'outgoing');
    expect(
      (await db.pendingMultiDeviceIncoming()).single['envelope_id'],
      'raw',
    );
    await commit('raw', 1, event('alice', 'received'));
    expect(await db.pendingMultiDeviceIncoming(), isEmpty);
  });

  for (final operation in ['incoming', 'outgoing', 'contacts']) {
    test('SQLITE_FULL leaves $operation retryable without partial commit', () async {
      await db.close();
      final errors = <String>[];
      // Test-only, pinned sqflite_common 2.5.9. The ordinary transaction
      // exception can expose only the second (rollback) error.
      // ignore: experimental_member_use
      final factory = SqfliteDatabaseFactoryLogger(
        databaseFactoryFfi,
        options: SqfliteLoggerOptions(
          type: SqfliteDatabaseFactoryLoggerType.invoke,
          log: (event) {
            if (event.error != null) {
              final detail = event.error.toString().toLowerCase();
              errors.add(
                detail.contains('sqlite_full') ||
                        detail.contains('database or disk is full')
                    ? 'full'
                    : 'other',
              );
            }
          },
        ),
      );
      db = AndroidDbStore.forTesting(
        databaseFactory: factory,
        databaseDirectory: directory.path,
      );
      await db.init('test-only-unencrypted');
      await applyContact('initial', contact(1, 'A', 'baseline'));
      final before = (await db.relayHa.pendingResults()).length;
      final text = 'w' * (128 * 1024);
      final sent = event('local', 'sent', text: text);
      final incoming = event('peer', 'in', text: text);
      if (operation == 'incoming') {
        await db.queueMultiDeviceIncoming(
          envelopeId: 'in',
          senderKeyId: 'device-peer',
          envelopeBase64: 'AQID',
        );
      }
      Future<void> write() async {
        switch (operation) {
          case 'incoming':
            await commit('in', 77, incoming);
          case 'outgoing':
            await db.stageMultiDeviceOutgoing(
              message: message(sent, direction: 'outgoing'),
              event: sent,
              envelopes: [intent('env', logical: 'sent')],
            );
          case 'contacts':
            await applyContact('update', contact(2, 'A', text));
        }
      }

      final raw = await factory.openDatabase(
        p.join(directory.path, 'envelope_chat_secure.db'),
      );
      Future<int> pragma(String sql) async =>
          (await raw.rawQuery('PRAGMA $sql')).single.values.single as int;
      final limit = await pragma('max_page_count');
      final current = await pragma('page_count');
      try {
        expect(await pragma('max_page_count=$current'), current);
        errors.clear();
        await expectLater(write(), throwsA(isA<DatabaseException>()));
        expect(errors.first, 'full');
      } finally {
        expect(await pragma('max_page_count=$limit'), limit);
      }
      await db.close();
      await db.init('test-only-unencrypted');
      expect((await db.getContact('peer'))!.remark, 'baseline');
      expect(await db.getMessages(), isEmpty);
      expect(await db.relayHa.pendingOutgoing(includeExpired: true), isEmpty);
      expect(await db.relayHa.pendingResults(), hasLength(before));
      if (operation == 'incoming') {
        expect((await db.pendingMultiDeviceIncoming()).single['envelope_id'], 'in');
      }
      await write();
      await db.close();
      await db.init('test-only-unencrypted');
      if (operation == 'contacts') {
        expect((await db.getContact('peer'))!.remark, text);
      } else {
        expect((await db.getMessages()).single.text, text);
      }
      if (operation == 'outgoing') {
        expect(await db.relayHa.pendingOutgoing(includeExpired: true), hasLength(1));
      } else {
        expect(await db.relayHa.pendingResults(), hasLength(before + 1));
      }
    });
  }

  for (final winnerFirst in [true, false]) {
    test('contact batch rollback, tombstone and reopen winnerFirst=$winnerFirst', () async {
      var sequence = 0;
      Future<void> receive(List<Map<String, Object?>> entries) async {
        final id = 'sync-${++sequence}';
        await db.commitMultiDeviceIncoming(
          opened: opened(id, sequence, {
            ...event('local', id),
            'event_kind': 'contact_sync',
            'conversation_id': 'local',
            'payload': {'contacts': entries},
          }),
          envelopeBase64: 'AQID',
          contacts: entries,
        );
      }

      Future<void> reopen() async {
        await db.close();
        db = AndroidDbStore.forTesting(
          databaseFactory: databaseFactoryFfi,
          databaseDirectory: directory.path,
        );
        await db.init('test-only-unencrypted');
      }

      final high = contact(3, 'Z', 'winner');
      final low = contact(3, 'A', 'loser');
      await receive([contact(2, 'A', 'original')]);
      await receive([winnerFirst ? high : low]);
      await receive([winnerFirst ? low : high]);
      expect((await db.getContact('peer'))!.remark, 'winner');
      final deleted = {...contact(4, 'A', 'deleted'), 'deleted': true};
      await receive([deleted]);
      await reopen();
      await receive([high]);
      expect(await db.getContact('peer'), isNull);
      final other = {
        ...contact(8, 'A', 'other'),
        'contact': {'key_id': 'second', 'display_name': 'Second'},
      };
      await expectLater(
        receive([other, contact(4, 'A', 'conflict')]),
        throwsA(isA<AndroidMultiDeviceRejected>()),
      );
      expect(await db.getContact('second'), isNull);
      expect(await db.getContact('peer'), isNull);
      expect((await db.multiDeviceContactSnapshot('A')).single['deleted'], true);
      await receive([other, contact(5, 'A', 'restored')]);
      await reopen();
      await receive([deleted, low]);
      expect((await db.getContact('peer'))!.remark, 'restored');
      expect((await db.getContact('second'))!.remark, 'other');
    });
  }

  test('Lamport merge handles reverse order, concurrent authors and stale snapshots without clocks', () async {
    await applyContact('c3', contact(3, 'A', 'new'));
    await applyContact('c1', contact(1, 'Z', 'old'));
    await applyContact('c2', contact(2, 'Z', 'old2'));
    expect((await db.getContact('peer'))!.remark, 'new');
    await applyContact('cz', contact(3, 'Z', 'concurrent-winner'));
    expect((await db.getContact('peer'))!.remark, 'concurrent-winner');
    await expectLater(
      applyContact('conflict', contact(3, 'Z', 'different')),
      throwsA(isA<AndroidMultiDeviceRejected>()),
    );
    await db.updateMultiDeviceContactRemark('peer', 'local edit', 'A');
    final snapshot = await db.multiDeviceContactSnapshot('A');
    expect(snapshot.single['revision'], 4);
    expect(await db.multiDeviceContactSnapshot('A'), snapshot);
    await applyContact('stale', contact(3, 'Z', 'concurrent-winner'));
    expect((await db.getContact('peer'))!.remark, 'local edit');
  });

  test('poison first item is Rejected and good next is Delivered; network failure remains durable', () async {
    for (final id in ['bad', 'good', 'network']) {
      await db.queueMultiDeviceIncoming(
        envelopeId: id,
        senderKeyId: 'device-alice',
        envelopeBase64: 'AQID',
      );
    }
    final queue = await db.pendingMultiDeviceIncoming();
    final sequence = <Object?>[];
    final lookahead = <Object?>[];
    final stats = await db.processMultiDeviceInbox(
      recipientKeyId: 'local-device',
      importEnvelope: (row, next) async {
        sequence.add(row['envelope_id']);
        lookahead.add(next?['envelope_id']);
        if (row['envelope_id'] == 'bad') {
          throw const AndroidMultiDeviceRejected(
            'envelope_id_mismatch',
            'bad outer ID',
          );
        }
        if (row['envelope_id'] == 'network') {
          throw const RelayHaException('TRANSPORT_ERROR');
        }
        return commit('good', 1, event('alice', 'valid'));
      },
    );
    expect(sequence, queue.map((row) => row['envelope_id']));
    expect(lookahead, [...sequence.skip(1), null]);
    expect(stats, {
      'imported': 1,
      'duplicates': 0,
      'quarantined': 1,
      'deferred_remaining': 1,
    });
    final results = await db.relayHa.pendingResults();
    expect(
      results.singleWhere((r) => r['envelope_id'] == 'bad')['outcome'],
      'rejected',
    );
    expect(
      results.singleWhere((r) => r['envelope_id'] == 'good')['outcome'],
      'delivered',
    );
    expect(results.where((r) => r['envelope_id'] == 'network'), isEmpty);
    expect(
      (await db.pendingMultiDeviceIncoming()).single['envelope_id'],
      'network',
    );
  });

  test('private conversation injection and foreign contact sync are rejected before DB effects', () {
    expect(
      () => validateMultiDeviceApplicationEvent({
        ...event('alice', 'id'),
        'conversation_id': 'group-1',
      }, 'local'),
      throwsA(isA<AndroidMultiDeviceRejected>()),
    );
    expect(
      () => validateMultiDeviceApplicationEvent({
        ...event('alice', 'id'),
        'event_kind': 'contact_sync',
        'conversation_id': 'local',
        'payload': {'contacts': []},
      }, 'local'),
      throwsA(isA<AndroidMultiDeviceRejected>()),
    );
  });

  test('delete tombstones survive stale snapshot, delayed mirror and explicit re-add', () async {
    await applyContact('base', contact(1, 'A', 'old'));
    expect(await db.deleteMultiDeviceContact('peer', 'A'), true);
    final tombstone = (await db.multiDeviceContactSnapshot('A')).single;
    expect(tombstone['deleted'], true);
    expect(tombstone['revision'], 2);
    expect(await db.hasMultiDeviceContactTombstone('peer'), true);
    await applyContact('stale-deleted', contact(1, 'Z', 'old'));
    expect(await db.getContact('peer'), isNull);
    await expectLater(
      applyContact('same-deleted-conflict', {...tombstone, 'deleted': false}),
      throwsA(isA<AndroidMultiDeviceRejected>()),
    );
    final mirror = event('local', 'late-mirror');
    await db.commitMultiDeviceIncoming(
      opened: opened('late-transport', 33, mirror),
      envelopeBase64: 'AQID',
      message: message(mirror, direction: 'outgoing'),
      provisionalContact: mirrorPeer,
    );
    expect(await db.getContact('peer'), isNull);
    expect((await db.getMessages()).single.direction, 'outgoing');
    await applyContact('explicit-readd', contact(3, 'W', 'restored'));
    expect((await db.getContact('peer'))!.remark, 'restored');
    expect(await db.hasMultiDeviceContactTombstone('peer'), false);
  });

  test('contact authors accept active and revoked historical devices but reject invented authors', () {
    Map<String, Object?> sync(String author) => {
      ...event('local', author),
      'event_kind': 'contact_sync',
      'conversation_id': 'local',
      'payload': {
        'contacts': [contact(1, author, 'remark')],
      },
    };
    validateMultiDeviceApplicationEvent(
      sync('active'),
      'local',
      authorizedContactAuthors: {'active', 'revoked'},
    );
    validateMultiDeviceApplicationEvent(
      sync('revoked'),
      'local',
      authorizedContactAuthors: {'active', 'revoked'},
    );
    expect(
      () => validateMultiDeviceApplicationEvent(
        sync('invented'),
        'local',
        authorizedContactAuthors: {'active', 'revoked'},
      ),
      throwsA(isA<AndroidMultiDeviceRejected>()),
    );
  });
}
