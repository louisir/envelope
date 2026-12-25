import 'dart:convert';
import 'dart:ffi';
import 'dart:io';
import 'dart:typed_data';

import 'package:envelope_app/envelope_native.dart';

import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/android_db_store.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

// SQLite staging boundary. Each policy exercises a real native invite, then
// uses placeholder signatures and children for transaction fault injection.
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

  Future<void> stage(
    AndroidGroupRecord group,
    List<AndroidGroupMemberRecord> members, {
    String actor = owner,
    String type = 'group_renamed',
    List<String>? recipients,
    String? eventId,
    String? firstId,
    String? firstContact,
    String? removed,
    String? candidate,
    String? voter,
    List<AndroidGroupMemberRecord>? committed,
  }) {
    final key = eventId ?? 'e-${group.epoch}';
    final payload = {
      'version': 1,
      'type': type,
      'event_id': key,
      'actor_key_id': actor,
      'created_at_unix_ms': group.updatedAtUnixMs,
      'group': group.toJson(),
      'members': members.map((m) => m.toJson()).toList(),
      'signature': 'signed-$key',
      'target_key_id': ?removed,
      'candidate_key_id': ?candidate,
      if (candidate != null)
        'endorsement': {
          'version': 1,
          'group_id': id,
          'epoch': group.epoch,
          'candidate_key_id': candidate,
          'endorser_key_id': voter ?? actor,
          'created_at_unix_ms': group.updatedAtUnixMs,
          'signature': 'vote',
        },
    };
    final targets =
        recipients ??
        [
          for (final m in members)
            if (androidGroupMemberShouldReceiveMembershipControl(m, actor) ||
                m.keyId == removed)
              m.keyId,
        ];
    return db.stageGroupControlTransition(
      group: group,
      members: committed ?? members,
      event: AndroidGroupEventRecord(
        eventId: key,
        groupId: id,
        epoch: group.epoch,
        type: type,
        actorKeyId: actor,
        createdAtUnixMs: group.updatedAtUnixMs,
        payloadJson: jsonEncode(payload),
        signature: 'signed-$key',
      ),
      children: [
        for (var i = 0; i < targets.length; i++)
          AndroidPendingEnvelopeRecord(
            envelopeId: i == 0 && firstId != null ? firstId : '$key-$i',
            logicalMessageId: 'group-event:$key',
            logicalKind: AndroidPendingEnvelopeKind.groupControl,
            recipientKeyId: targets[i],
            recipientDisplayName: targets[i],
            recipientContactJson: i == 0 && firstContact != null
                ? firstContact
                : member(targets[i]).contactJson,
            envelopeBase64: 'AQID',
            createdAtUnixMs: group.updatedAtUnixMs,
            childIndex: i,
            childCount: targets.length,
          ),
      ],
    );
  }

  Future<void> unchanged() async {
    expect((await db.getGroup(id))!.epoch, 1);
    expect(await db.getGroupEvents(groupId: id), isEmpty);
    expect(await db.getPendingEnvelopes(), isEmpty);
  }

  for (final policy in AndroidGroupPolicy.values) {
    test(
      '$policy real signed invite survives reopen with two distinct sealed children',
      () async {
        final library = Platform.environment['ENVELOPE_HA_FFI_LIBRARY'];
        final native = library == null
            ? EnvelopeNative.load(Directory('../..').absolute)
            : EnvelopeNative.fromLibrary(DynamicLibrary.open(library));
        final identities = [
          for (var i = 0; i < 3; i++)
            native.recoverIdentity(
              displayName: 'lab-$i',
              recoveryPhrase: native.generateRecoveryPhrase(),
            ),
        ];
        final signer = identities.first;
        final group = current(policy).copyWith(ownerKeyId: signer.keyId);
        final people = [
          for (final person in identities)
            AndroidGroupMemberRecord(
              groupId: id,
              keyId: person.keyId,
              displayName: person.displayName,
              contactJson: person.contactJson,
              role: person == signer ? 'owner' : 'member',
              status: person == signer ? 'active' : 'pending',
              trustState: person == signer
                  ? 'verified'
                  : policy == 'consensus'
                  ? 'consensus_pending'
                  : 'inviter',
              invitedByKeyId: person == signer ? null : signer.keyId,
              updatedAtUnixMs: 1,
            ),
        ];
        const context = 'envelope/v1/group/event';
        const mime = 'application/vnd.westwardsoft.envelope.group-control+json';
        final payload = {
          'version': 1,
          'type': 'group_invite',
          'event_id': 'invite',
          'actor_key_id': signer.keyId,
          'created_at_unix_ms': 1,
          'group': group.toJson(),
          'members': people.map((m) => m.toJson()).toList(),
        };
        final signed = native.signContextPayload(
          identityJson: signer.identityJson,
          context: context,
          payload: jsonEncode(payload),
        );
        final wire = jsonEncode({...payload, 'signature': signed.signature});
        final children = <AndroidPendingEnvelopeRecord>[];
        for (final target in identities.skip(1)) {
          final envelope = native.encryptOpaqueFile(
            identityJson: signer.identityJson,
            recipientContactJson: target.contactJson,
            filename: 'group-control.json',
            mime: mime,
            payloadBytes: Uint8List.fromList(utf8.encode(wire)),
            messageCounter: children.length + 1,
          );
          children.add(
            AndroidPendingEnvelopeRecord(
              envelopeId: envelope.envelopeId,
              logicalMessageId: 'group-event:invite',
              logicalKind: AndroidPendingEnvelopeKind.groupControl,
              recipientKeyId: target.keyId,
              recipientDisplayName: target.displayName,
              recipientContactJson: target.contactJson,
              envelopeBase64: envelope.envelopeBase64,
              createdAtUnixMs: 1,
              childIndex: children.length,
              childCount: 2,
            ),
          );
        }
        await db.stageGroupControlTransition(
          group: group,
          members: people,
          event: AndroidGroupEventRecord(
            eventId: 'invite',
            groupId: id,
            type: 'group_invite',
            epoch: 1,
            actorKeyId: signer.keyId,
            createdAtUnixMs: 1,
            payloadJson: wire,
            signature: signed.signature,
          ),
          children: children,
        );
        await db.close();
        await open();
        final pending = await db.getPendingEnvelopes();
        expect(
          pending.map((e) => e.recipientKeyId),
          unorderedEquals(identities.skip(1).map((p) => p.keyId)),
        );
        expect(pending.map((e) => e.envelopeId).toSet(), hasLength(2));
        for (final child in pending) {
          final receiver = identities.singleWhere(
            (p) => p.keyId == child.recipientKeyId,
          );
          final other = identities.skip(1).singleWhere((p) => p != receiver);
          expect(
            () => native.decryptOpaquePayload(
              identityJson: other.identityJson,
              senderContactJson: signer.contactJson,
              envelopeBase64: child.envelopeBase64,
            ),
            throwsA(isA<EnvelopeNativeException>()),
          );
          final plain = native.decryptOpaquePayload(
            identityJson: receiver.identityJson,
            senderContactJson: signer.contactJson,
            envelopeBase64: child.envelopeBase64,
          );
          expect(plain.envelopeId, child.envelopeId);
          expect(plain.recipientKeyId, receiver.keyId);
          expect(plain.mime, mime);
          final received = utf8.decode(plain.payloadBytes);
          expect(received, wire);
          final body = jsonDecode(received) as Map<String, dynamic>;
          final signature = body.remove('signature') as String;
          final verified = native.verifyContactSignature(
            contactJson: signer.contactJson,
            context: context,
            payload: jsonEncode(body),
            signature: signature,
          );
          expect(verified.valid, isTrue);
          expect(verified.keyId, signer.keyId);
          // Persist the actual decrypted invite on an independent recipient.
          final folder = await dir.createTemp('receiver-');
          final inbox = AndroidDbStore.forTesting(
            databaseFactory: databaseFactoryFfi,
            databaseDirectory: folder.path,
          );
          try {
            await inbox.init('test-only-not-encrypted');
            Future<bool> deliver() => inbox.importGroupControlTransition(
              group: AndroidGroupRecord.fromJson(body['group'] as Map),
              members: [
                for (final item in body['members'] as List)
                  AndroidGroupMemberRecord.fromJson(item as Map),
              ],
              event: AndroidGroupEventRecord(
                eventId: 'invite',
                groupId: id,
                epoch: 1,
                type: 'group_invite',
                actorKeyId: signer.keyId,
                createdAtUnixMs: 1,
                payloadJson: received,
                signature: signature,
              ),
              message: AndroidMessageRecord(
                envelopeId: plain.envelopeId,
                conversationId: signer.keyId,
                direction: 'incoming',
                peerKeyId: signer.keyId,
                peerDisplayName: signer.displayName,
                createdAtUnixMs: 2,
                messageCounter: plain.messageCounter,
                text: 'invite',
                opaqueEnvelopeBase64: child.envelopeBase64,
              ),
              recipientIdentityKeyId: receiver.keyId,
              createRelayResult: true,
            );
            expect(await deliver(), isTrue);
            await inbox.close();
            await inbox.init('test-only-not-encrypted');
            expect(await deliver(), isFalse);
            expect(
              (await inbox.getGroupMember(
                groupId: id,
                keyId: receiver.keyId,
              ))!.isPending,
              isTrue,
            );
            expect(await inbox.getGroupEvents(groupId: id), hasLength(1));
            final result = (await inbox.relayHa.pendingResults()).single;
            expect(result['envelope_id'], plain.envelopeId);
            expect(result['outcome'], 'delivered');
          } finally {
            await inbox.close();
          }
        }
      },
    );
    final renamed = current(policy)
        .copyWith(name: 'renamed', epoch: 2, updatedAtUnixMs: 2);
    final afterRemoval = [
      for (final m in roster)
        m.keyId == 'second'
            ? m.copyWith(
                status: 'removed',
                trustState: 'unverified',
                updatedAtUnixMs: 2,
              )
            : m,
    ];
    test('$policy stale rename cannot undo a committed removal', () async {
      await seed(policy);
      await stage(
        current(policy).copyWith(epoch: 2, updatedAtUnixMs: 2),
        afterRemoval,
        type: 'member_removed',
        removed: 'second',
        eventId: 'removal',
      );
      await expectLater(stage(renamed, roster), throwsStateError);
      await db.close();
      await open();
      expect(
        (await db.getGroupMember(groupId: id, keyId: 'second'))!.status,
        'removed',
      );
      expect((await db.getGroupEvents(groupId: id)).single.eventId, 'removal');
      expect(
        (await db.getPendingEnvelopes()).map((m) => m.recipientKeyId),
        unorderedEquals(['first', 'second', 'third']),
      );
    });
    test('$policy non-owner must not rename', () async {
      await seed(policy);
      await expectLater(
        stage(renamed, roster, actor: 'first'),
        throwsStateError,
      );
      await unchanged();
    });
    test('$policy rejects stale trust and roster changes', () async {
      await seed(policy);
      await db.upsertGroupMember(
        roster[1].copyWith(trustState: 'unverified', updatedAtUnixMs: 2),
      );
      await expectLater(stage(renamed, roster), throwsStateError);
      await unchanged();
    });
    test('$policy pending invitee must receive the control', () async {
      await seed(policy);
      await expectLater(
        stage(renamed, roster, recipients: ['first', 'second']),
        throwsStateError,
      );
      await unchanged();
    });
    test('$policy duplicate target cannot hide a missing target', () async {
      await seed(policy);
      await expectLater(
        stage(renamed, roster, recipients: ['first', 'first', 'third']),
        throwsStateError,
      );
      await unchanged();
    });
    test('$policy wrong contact cannot enter the control queue', () async {
      await seed(policy);
      await expectLater(
        stage(renamed, roster, firstContact: member('second').contactJson),
        throwsStateError,
      );
      await unchanged();
    });
    test('$policy reused event cannot overwrite previous fanout', () async {
      await seed(policy);
      await stage(renamed, roster);
      await expectLater(
        stage(
          renamed.copyWith(name: 'again', epoch: 3, updatedAtUnixMs: 3),
          roster,
          eventId: 'e-2',
        ),
        throwsA(anyOf(isA<StateError>(), isA<DatabaseException>())),
      );
      expect((await db.getGroup(id))!.epoch, 2);
      expect(await db.getPendingEnvelopes(), hasLength(3));
    });
    test(
      '$policy child collision must roll back new event and siblings',
      () async {
        await seed(policy);
        await stage(renamed, roster);
        await expectLater(
          stage(
            renamed.copyWith(name: 'again', epoch: 3, updatedAtUnixMs: 3),
            roster,
            firstId: 'e-2-1',
          ),
          throwsA(anyOf(isA<StateError>(), isA<DatabaseException>())),
        );
        expect((await db.getGroup(id))!.epoch, 2);
        expect((await db.getGroupEvents(groupId: id)).single.eventId, 'e-2');
        expect(await db.getPendingEnvelopes(), hasLength(3));
      },
    );

    test(
      '$policy create, accept, rename, avatar, invite and decline',
      () async {
        final initial = [
          member(owner),
          member('first', status: 'pending'),
          member('second', status: 'pending'),
        ];
        final group = current(policy);
        await stage(group, initial, type: 'group_invite');
        final consensus = policy == AndroidGroupPolicy.consensus;
        final proposal = [
          initial.first,
          initial[1].copyWith(
            status: consensus ? 'accepted' : 'active',
            trustState: consensus ? 'consensus_pending' : 'verified',
            updatedAtUnixMs: 2,
          ),
          initial.last,
        ];
        final active = [
          initial.first,
          proposal[1].copyWith(
            status: 'active',
            trustState: 'verified',
            joinedAtUnixMs: 2,
          ),
          initial.last,
        ];
        final second = group.copyWith(epoch: 2, updatedAtUnixMs: 2);
        if (!consensus) proposal[1] = active[1];
        await stage(
          second,
          proposal,
          actor: 'first',
          type: 'member_accepted',
          committed: active,
        );
        final third = second.copyWith(
          epoch: 3,
          name: 'new',
          updatedAtUnixMs: 3,
        );
        await stage(third, active);
        final fourth = third.copyWith(
          epoch: 4,
          avatarSeed: 'avatar',
          updatedAtUnixMs: 4,
        );
        await stage(fourth, active, type: 'group_avatar_updated');
        final invited = [...active, member('late', status: 'pending')];
        final fifth = fourth.copyWith(epoch: 5, updatedAtUnixMs: 5);
        await stage(fifth, invited, type: 'group_invite');
        await stage(
          fifth.copyWith(epoch: 6, updatedAtUnixMs: 6),
          [
            ...active,
            invited.last.copyWith(status: 'left', updatedAtUnixMs: 6),
          ],
          actor: 'late',
          type: 'member_left',
        );
        await db.close();
        await open();
        expect((await db.getGroup(id))!.epoch, 6);
        expect((await db.getGroup(id))!.isActive, isTrue);
        expect(
          (await db.getGroupMember(groupId: id, keyId: 'first'))!.isActive,
          isTrue,
        );
        expect(
          (await db.getGroupMember(groupId: id, keyId: 'late'))!.status,
          'left',
        );
        expect(await db.getGroupEvents(groupId: id), hasLength(6));
        expect(await db.getPendingEnvelopes(), hasLength(14));
      },
    );
    test(
      '$policy owner departure dissolves even with three remaining',
      () async {
        await seed(policy);
        final left = [
          roster.first.copyWith(status: 'left', updatedAtUnixMs: 2),
          ...roster.skip(1),
        ];
        final leaving = current(policy).copyWith(epoch: 2, updatedAtUnixMs: 2);
        await expectLater(
          stage(leaving, left, type: 'member_left'),
          throwsStateError,
        );
        await unchanged();
        await stage(
          leaving.copyWith(isActive: false),
          left,
          type: 'member_left',
        );
        expect((await db.getGroup(id))!.isActive, isFalse);
        await expectLater(
          stage(renamed.copyWith(epoch: 3, updatedAtUnixMs: 3), roster),
          throwsStateError,
        );
        expect(await db.getPendingEnvelopes(), hasLength(3));
      },
    );
    test(
      '$policy same-version changes cannot replace a pending member',
      () async {
        await seed(policy);
        final edited = [...roster.take(3), member('third', status: 'active')];
        await db.upsertGroupMember(edited.last);
        await expectLater(stage(renamed, roster), throwsStateError);
        await unchanged();
      },
    );
    test('$policy missing and unannounced audiences are blocked', () async {
      await seed(policy);
      await expectLater(
        stage(renamed, roster, recipients: []),
        throwsStateError,
      );
      await expectLater(stage(renamed, roster.sublist(0, 3)), throwsStateError);
      await expectLater(
        stage(renamed, [...roster, member('guest')]),
        throwsStateError,
      );
      await expectLater(
        stage(renamed.copyWith(epoch: 4), roster),
        throwsStateError,
      );
      await expectLater(
        stage(renamed, roster, firstContact: '{}'),
        throwsStateError,
      );
      await unchanged();
    });
    test(
      '$policy edited local copy cannot override the signed member list',
      () async {
        await seed(policy);
        await expectLater(
          stage(
            renamed,
            roster,
            committed: [...roster.take(3), member('third')],
          ),
          throwsStateError,
        );
        await unchanged();
      },
    );
    test(
      '$policy mutating the input list cannot corrupt the staged audience',
      () async {
        await seed(policy);
        final supplied = [...roster];
        final accepted = stage(renamed, supplied);
        supplied[1] = member('impostor');
        await accepted;
        expect(await db.getGroupMember(groupId: id, keyId: 'impostor'), isNull);
        expect(await db.getPendingEnvelopes(), hasLength(3));
      },
    );
  }
  test(
    'consensus endorsement binds the actor and permits local admission',
    () async {
      const policy = AndroidGroupPolicy.consensus;
      final candidate = member(
        'third',
        status: 'accepted',
      ).copyWith(trustState: 'consensus_pending');
      final selected = [...roster.take(3), candidate];
      await db.upsertGroup(current(policy));
      await db.upsertGroupMembers(selected);
      final change = current(policy).copyWith(epoch: 2, updatedAtUnixMs: 2);
      await expectLater(
        stage(
          change,
          selected,
          type: 'member_endorsed',
          actor: 'first',
          candidate: 'third',
          voter: 'other',
        ),
        throwsStateError,
      );
      await expectLater(
        stage(
          change,
          selected,
          type: 'member_endorsed',
          actor: 'third',
          candidate: 'third',
        ),
        throwsStateError,
      );
      await unchanged();
      await stage(
        change,
        selected,
        type: 'member_endorsed',
        actor: 'first',
        candidate: 'third',
        committed: [
          ...roster.take(3),
          candidate.copyWith(
            status: 'active',
            trustState: 'verified',
            joinedAtUnixMs: 2,
            updatedAtUnixMs: 2,
          ),
        ],
      );
      expect(
        (await db.getGroupMember(groupId: id, keyId: 'third'))!.isActive,
        isTrue,
      );
      expect(await db.getPendingEnvelopes(), hasLength(3));
    },
  );
}
