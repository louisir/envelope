import 'dart:io';
import 'dart:convert';

import 'package:envelope_app/android_mailbox_reliability.dart';
import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/android_db_store.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

// Transaction tests use synthetic signatures after the importer verification boundary.
void main() {
  sqfliteFfiInit();
  late Directory dir;
  late AndroidDbStore db;
  Future<void> open() async {
    db = AndroidDbStore.forTesting(
      databaseFactory: databaseFactoryFfi,
      databaseDirectory: dir.path,
    );
    await db.init('test-only-not-encrypted');
  }

  setUp(() async {
    dir = await Directory.systemTemp.createTemp('group-control-');
    await open();
  });
  tearDown(() async {
    await db.close();
    await dir.delete(recursive: true);
  });
  const owner = 'owner';
  const id = 'group';
  AndroidGroupMemberRecord member(String key, {String status = 'active'}) =>
      AndroidGroupMemberRecord(
        groupId: id,
        keyId: key,
        displayName: key,
        contactJson: jsonEncode({'key_id': key}),
        role: key == owner ? 'owner' : 'member',
        status: status,
        trustState: 'verified',
        invitedByKeyId: key == owner ? null : owner,
        updatedAtUnixMs: 1,
      );
  final roster = [
    member(owner),
    member('first'),
    member('second'),
    member('third', status: 'pending'),
  ];
  AndroidGroupRecord current(String policy) => AndroidGroupRecord(
    groupId: id,
    name: 'group',
    ownerKeyId: owner,
    policy: policy,
    epoch: 1,
    createdAtUnixMs: 1,
    updatedAtUnixMs: 1,
  );
  Future<void> seed(String policy) async {
    await db.upsertGroup(current(policy));
    await db.upsertGroupMembers(roster);
  }

  Future<bool> receive(
    AndroidGroupRecord group,
    List<AndroidGroupMemberRecord> signed, {
    String actor = owner,
    String type = 'group_renamed',
    String? target,
    String? sender,
    String key = 'rename',
    String? envelope,
    int counter = 2,
    List<AndroidGroupMemberRecord>? stored,
  }) {
    final payload = {
      'version': 1,
      'type': type,
      'event_id': key,
      'created_at_unix_ms': 5,
      'actor_key_id': actor,
      'group': group.toJson(),
      'members': [for (final m in signed) m.toJson()],
      'target_key_id': ?target,
      'signature': 'signed-$key',
    };
    return db.importGroupControlTransition(
      group: group,
      members: stored ?? signed,
      event: AndroidGroupEventRecord(
        eventId: key,
        groupId: group.groupId,
        epoch: group.epoch,
        type: type,
        actorKeyId: actor,
        createdAtUnixMs: 5,
        payloadJson: jsonEncode(payload),
        signature: 'signed-$key',
      ),
      message: AndroidMessageRecord(
        envelopeId: envelope ?? 'envelope-$key',
        conversationId: group.groupId,
        direction: 'incoming',
        peerKeyId: sender ?? actor,
        peerDisplayName: actor,
        createdAtUnixMs: 6,
        messageCounter: counter,
        text: 'notice',
        opaqueEnvelopeBase64: 'AQID',
      ),
      recipientIdentityKeyId: 'first',
      createRelayResult: true,
    );
  }

  final invalid = throwsA(isA<AndroidInvalidEnvelopePayloadException>());
  for (final policy in AndroidGroupPolicy.values) {
    final group = current(policy).copyWith(epoch: 2, updatedAtUnixMs: 2);
    final removed = [
      for (final m in roster)
        m.keyId == 'second' ? m.copyWith(status: 'removed') : m,
    ];
    test(
      '$policy independent same-epoch accepts merge only each actor',
      () async {
        final base = [
          for (final m in roster)
            m.keyId == 'second' ? member('second', status: 'pending') : m,
        ];
        await db.upsertGroup(current(policy));
        await db.upsertGroupMembers(base);
        final status = policy == 'consensus' ? 'accepted' : 'active';
        Future<bool> apply(String actor, int ts) => receive(
          group.copyWith(updatedAtUnixMs: ts),
          [
            for (final m in base)
              m.keyId == actor
                  ? m.copyWith(status: status, updatedAtUnixMs: ts)
                  : m,
          ],
          actor: actor,
          key: 'accept-$actor',
          type: 'member_accepted',
        );
        expect(await apply('second', 15), isTrue);
        expect(await apply('third', 12), isTrue);
        await db.close();
        await open();
        expect((await db.getGroup(id))!.updatedAtUnixMs, 15);
        for (final who in ['second', 'third']) {
          expect(
            (await db.getGroupMember(groupId: id, keyId: who))!.status,
            status,
          );
        }
        expect(await db.getGroupEvents(groupId: id), hasLength(2));
        expect(await db.relayHa.pendingResults(), hasLength(2));
      },
    );
    test('$policy stale rename cannot undo removal across restart', () async {
      await seed(policy);
      expect(
        await receive(
          group,
          removed,
          type: 'member_removed',
          target: 'second',
          key: 'remove',
          counter: 1,
        ),
        isTrue,
      );
      await expectLater(
        receive(group.copyWith(name: 'stale'), roster),
        invalid,
      );
      await db.close();
      await open();
      expect(
        (await db.getGroupMember(groupId: id, keyId: 'second'))!.status,
        'removed',
      );
      expect(await db.getMessage('envelope-rename'), isNull);
      expect(await db.getGroupEvents(groupId: id), hasLength(1));
      expect(await db.relayHa.pendingResults(), hasLength(1));
      expect(
        await receive(
          group.copyWith(epoch: 3, name: 'legal'),
          removed,
          key: 'fresh',
        ),
        isTrue,
      );
    });
    test('$policy event IDs stay bound to one group across restart', () async {
      await seed(policy);
      const other = 'group-two';
      final second = AndroidGroupRecord.fromJson({
        ...current(policy).toJson(),
        'group_id': other,
      });
      final members = [
        for (final m in roster)
          AndroidGroupMemberRecord.fromJson({...m.toJson(), 'group_id': other}),
      ];
      await db.upsertGroup(second);
      await db.upsertGroupMembers(members);
      expect(await receive(group.copyWith(name: 'One'), roster), isTrue);
      await db.close();
      await open();
      final next = second.copyWith(name: 'Two', epoch: 2, updatedAtUnixMs: 2);
      await expectLater(
        receive(next, members, counter: 3, envelope: 'conflict'),
        invalid,
      );
      expect(await db.getMessage('conflict'), isNull);
      expect(await db.getGroupEvents(groupId: other), isEmpty);
      expect((await db.getGroup(other))!.epoch, 1);
      expect(await db.relayHa.pendingResults(), hasLength(1));
      expect(await receive(next, members, counter: 3, key: 'second'), isTrue);
      expect((await db.getGroup(id))!.name, 'One');
      expect((await db.getGroup(other))!.name, 'Two');
      expect(await db.relayHa.pendingResults(), hasLength(2));
    });
    test('$policy owner departure is terminal', () async {
      await seed(policy);
      final left = [
        for (final m in roster)
          m.keyId == owner ? m.copyWith(status: 'left') : m,
      ];
      expect(
        await receive(
          group.copyWith(isActive: false),
          left,
          type: 'member_left',
          key: 'leave',
          counter: 1,
        ),
        isTrue,
      );
      await expectLater(
        receive(group.copyWith(epoch: 3, name: 'stale'), roster),
        invalid,
      );
      expect((await db.getGroup(id))!.isActive, isFalse);
    });
    for (final violation in [
      'nonowner',
      'sender',
      'other-removal',
      'omitted',
      'resurrection',
      'contact',
      'unexpected',
      'unsigned-change',
      'wrong-target',
      'no-recipient',
    ]) {
      test('$policy rejects $violation atomically', () async {
        await seed(policy);
        if (violation == 'resurrection') await db.upsertGroupMember(removed[2]);
        final proposal = switch (violation) {
          'other-removal' || 'wrong-target' => removed,
          'omitted' => roster.take(3).toList(),
          'no-recipient' => roster.where((m) => m.keyId != 'first').toList(),
          'contact' => [
            for (final m in roster)
              m.keyId == 'second'
                  ? m.copyWith(contactJson: '{"key_id":"other"}')
                  : m,
          ],
          'unexpected' => [...roster, member('extra')],
          _ => roster,
        };
        await expectLater(
          receive(
            group,
            proposal,
            type: violation == 'wrong-target'
                ? 'member_removed'
                : 'group_renamed',
            target: violation == 'wrong-target' ? 'third' : null,
            actor: violation == 'nonowner' ? 'second' : owner,
            sender: violation == 'sender' ? 'second' : null,
            stored: violation == 'unsigned-change' ? removed : null,
          ),
          invalid,
        );
        expect(await db.getMessage('envelope-rename'), isNull);
        expect(await db.getGroupEvents(groupId: id), isEmpty);
        expect(await db.relayHa.pendingResults(), isEmpty);
        expect((await db.getGroup(id))!.epoch, 1);
      });
    }
  }
}
