import 'dart:convert';
import 'dart:io';

import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/android_db_store.dart';
import 'package:envelope_app/android_group_delivery.dart';
import 'package:envelope_app/android_mailbox_reliability.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

// Real SQLite and private files. Native encryption, MediaStore and the lock
// screen are represented by already encrypted children and injected callbacks.
void main() {
  sqfliteFfiInit();
  late Directory dir;
  late AndroidDbStore db;
  const id = 'group';
  const me = 'self';
  const owner = 'owner';
  const other = 'other';
  const unverified = AndroidGroupTrustState.unverified;
  const verified = AndroidGroupTrustState.verified;
  const removed = AndroidGroupMemberStatus.removed;

  Future<void> open() async {
    db = AndroidDbStore.forTesting(
      databaseFactory: databaseFactoryFfi,
      databaseDirectory: dir.path,
    );
    await db.init('test-only-not-encrypted');
  }

  setUp(() async {
    dir = await Directory.systemTemp.createTemp('envelope-group-');
    await open();
  });
  tearDown(() async {
    await db.close();
    await dir.delete(recursive: true);
  });

  AndroidGroupRecord group(String policy, {int epoch = 1}) =>
      AndroidGroupRecord(
        groupId: id,
        name: 'group',
        ownerKeyId: owner,
        policy: policy,
        epoch: epoch,
        createdAtUnixMs: 10,
        updatedAtUnixMs: 10 + epoch,
      );
  AndroidGroupMemberRecord member(String key, {String trust = verified}) =>
      AndroidGroupMemberRecord(
        groupId: id,
        keyId: key,
        displayName: key,
        contactJson: jsonEncode({'key_id': key}),
        role: key == owner
            ? AndroidGroupMemberRole.owner
            : AndroidGroupMemberRole.member,
        status: AndroidGroupMemberStatus.active,
        trustState: trust,
        joinedAtUnixMs: 10,
        updatedAtUnixMs: 10,
      );
  AndroidGroupEventRecord event(String type, int epoch, String actor) =>
      AndroidGroupEventRecord(
        eventId: 'event-$epoch',
        groupId: id,
        type: type,
        epoch: epoch,
        actorKeyId: actor,
        createdAtUnixMs: 10 + epoch,
        payloadJson: '{}',
      );
  AndroidMessageRecord message(String key, {int? incoming}) =>
      AndroidMessageRecord(
        envelopeId: key,
        conversationId: id,
        direction: incoming == null ? 'outgoing' : 'incoming',
        peerKeyId: incoming == null ? id : owner,
        peerDisplayName: 'sender',
        createdAtUnixMs: 10,
        messageCounter: incoming ?? 1,
        text: 'text',
        opaqueEnvelopeBase64: 'AQID',
      );

  Future<void> seed(String policy) async {
    await db.upsertGroup(group(policy));
    await db.upsertGroupMembers([
      member(me),
      member(owner),
      member(other, trust: unverified),
      member('candidate').copyWith(status: AndroidGroupMemberStatus.accepted),
    ]);
  }

  Future<AndroidGroupAudience> select({bool Function()? session}) async =>
      AndroidGroupAudience(
        group: (await db.getGroup(id))!,
        members: await db.getGroupMembers(groupId: id),
        selfKeyId: me,
        sessionCurrent: session ?? () => true,
      );
  Future<AndroidGroupMemberRecord> read(String key) async =>
      (await db.getGroupMember(groupId: id, keyId: key))!;
  Future<bool> receive(
    String type,
    AndroidGroupRecord record,
    List<AndroidGroupMemberRecord> roster, {
    int? counter,
  }) async {
    final full = <String, AndroidGroupMemberRecord>{
      for (final m in await db.getGroupMembers(groupId: id)) m.keyId: m,
      for (final m in roster) m.keyId: m,
    }.values.toList();
    final metadata = {
      'version': 1,
      'event_id': 'event-${record.epoch}',
      'actor_key_id': owner,
      'created_at_unix_ms': record.updatedAtUnixMs,
      'signature': 'signed',
      'type': type,
      'group': record.toJson(),
      'members': [for (final m in full) m.toJson()],
      if (type == 'member_removed') 'target_key_id': other,
    };
    return db.importGroupControlTransition(
      group: record,
      members: full,
      event: AndroidGroupEventRecord(
        eventId: 'event-${record.epoch}',
        groupId: id,
        epoch: record.epoch,
        type: type,
        actorKeyId: owner,
        createdAtUnixMs: record.updatedAtUnixMs,
        payloadJson: jsonEncode(metadata),
        signature: 'signed',
      ),
      message: message(
        'in-${counter ?? record.epoch}',
        incoming: counter ?? record.epoch,
      ),
      recipientIdentityKeyId: me,
    );
  }

  Future<void> stage(
    AndroidGroupAudience selected,
    int parts, {
    bool wrong = false,
  }) {
    final targets = selected.recipients;
    final total = targets.length * parts;
    return db.stageOutboundEnvelopeBatch(
      audience: selected,
      partsPerMember: parts,
      logicalMessage: message('out'),
      groupEvent: parts == 1
          ? event('group_message', selected.group.epoch, me)
          : null,
      children: [
        for (var i = 0; i < total; i++)
          AndroidPendingEnvelopeRecord(
            envelopeId: 'child-$i',
            logicalMessageId: 'out',
            recipientKeyId: wrong && i == total - 1
                ? 'intruder'
                : targets[i ~/ parts].keyId,
            recipientDisplayName: targets[i ~/ parts].displayLabel,
            recipientContactJson: targets[i ~/ parts].contactJson,
            envelopeBase64: 'AQID',
            createdAtUnixMs: 10,
            childIndex: i,
            childCount: total,
          ),
      ],
    );
  }

  Future<void> expectUnsent() async {
    expect(await db.getMessage('out'), isNull);
    expect(await db.getPendingEnvelopes(), isEmpty);
    expect(
      (await db.getGroupEvents(groupId: id)).where((e) => e.actorKeyId == me),
      isEmpty,
    );
  }

  for (final policy in AndroidGroupPolicy.values) {
    test('$policy cannot silently omit eligible members without a contact', () async {
      await seed(policy);
      await db.upsertGroupMember(member(other));
      await db.upsertGroupMember(member(owner).copyWith(contactJson: ' '));
      await expectLater(select(), throwsStateError);
      await expectUnsent();
    });
    for (final parts in [1, 3]) {
      test(
        '$policy $parts parts commit exact recipients, preserve retry after departure',
        () async {
          await seed(policy);
          final selected = await select();
          final expected = [
            owner,
            if (policy != AndroidGroupPolicy.verified) other,
          ];
          expect(
            selected.recipients.map((m) => m.keyId),
            unorderedEquals(expected),
          );
          await stage(selected, parts);
          await db.upsertGroupMember(member(owner).copyWith(status: removed));
          await db.close();
          await open();
          final queued = await db.getOutboundEnvelopeBatch('out');
          expect(
            queued.map((m) => m.recipientKeyId),
            unorderedEquals([
              for (final key in expected) ...List.filled(parts, key),
            ]),
          );
        },
      );
      test(
        '$policy $parts parts removal during encryption never stages stale children',
        () async {
          await seed(policy);
          final selected = await select();
          expect(
            await receive('member_removed', group(policy, epoch: 2), [
              member(other).copyWith(status: removed),
            ]),
            isTrue,
          );
          await expectLater(stage(selected, parts), throwsStateError);
          await expectUnsent();
        },
      );
    }

    for (final change in ['contact', 'self', 'addition', 'closed', 'epoch']) {
      test('$policy catches $change while file picker is open', () async {
        await seed(policy);
        final selected = await select();
        switch (change) {
          case 'contact':
            await db.upsertGroupMember(
              member(owner).copyWith(contactJson: '{}'),
            );
          case 'self':
            await db.upsertGroupMember(member(me).copyWith(status: removed));
          case 'addition':
            await db.upsertGroupMember(member('late'));
          case 'closed':
            await db.upsertGroup(group(policy).copyWith(isActive: false));
          case 'epoch':
            await db.upsertGroup(group(policy, epoch: 2));
        }
        await expectLater(stage(selected, 3), throwsStateError);
        await expectUnsent();
      });
    }
    test('$policy rejects substituted file recipient', () async {
      await seed(policy);
      await expectLater(
        stage(await select(), 3, wrong: true),
        throwsStateError,
      );
      await expectUnsent();
    });
    test('$policy loses session just before transaction returns', () async {
      await seed(policy);
      var checks = 0;
      final selected = await select(session: () => ++checks < 4);
      await expectLater(stage(selected, 1), throwsStateError);
      expect(checks, 4);
      await expectUnsent();
    });
    test('$policy received text cannot restore prior roster', () async {
      await seed(policy);
      final selected = await select();
      await db.upsertGroupMember(member(other).copyWith(status: removed));
      expect(
        await receive('group_message', selected.group, selected.members),
        isTrue,
      );
      expect((await read(other)).status, removed);
    });
  }

  test('verified groups ignore remote trust, retain local decisions only for unchanged contacts', () async {
    const policy = AndroidGroupPolicy.verified;
    expect(
      await receive('group_invite', group(policy), [
        member(me).copyWith(status: 'pending', invitedByKeyId: owner),
        member(owner),
        member(other).copyWith(status: 'pending', invitedByKeyId: owner),
      ]),
      isTrue,
    );
    expect((await read(owner)).trustState, AndroidGroupTrustState.inviter);
    expect((await read(other)).trustState, unverified);
    await db.upsertGroupMember((await read(me)).copyWith(status: 'active'));
    await db.upsertGroupMember((await read(other)).copyWith(status: 'active'));
    final selected = await select();
    await db.verifyGroupMember(selected.group, await read(other));
    await expectLater(stage(selected, 1), throwsStateError);
    expect(
      await receive('group_renamed', group(policy, epoch: 2), [
        (await read(other)).copyWith(trustState: unverified),
      ]),
      isTrue,
    );
    expect((await read(other)).trustState, verified);
    // A rename cannot replace a previously verified contact.
    await expectLater(
      receive('group_renamed', group(policy, epoch: 3), [
        (await read(other)).copyWith(contactJson: '{"changed":true}'),
      ]),
      throwsA(isA<AndroidInvalidEnvelopePayloadException>()),
    );
    expect((await read(other)).trustState, verified);
    expect((await read(other)).contactJson, member(other).contactJson);
    await expectUnsent();
  });
  test('later group invite requires the signed pending recipient and a viable prior group', () {
    final g = group(AndroidGroupPolicy.consensus, epoch: 4);
    final pending = AndroidGroupMemberRecord(
      groupId: id, keyId: me, displayName: me, contactJson: jsonEncode({'key_id': me}),
      role: AndroidGroupMemberRole.member, status: AndroidGroupMemberStatus.pending,
      trustState: AndroidGroupTrustState.consensusPending,
      invitedByKeyId: owner, updatedAtUnixMs: g.updatedAtUnixMs,
    );
    final prior = [
      member(owner),
      for (final key in [other, 'third']) member(key).copyWith(invitedByKeyId: owner),
    ];
    final proposal = {
      'type': 'group_invite', 'actor_key_id': owner,
      'created_at_unix_ms': g.updatedAtUnixMs, 'invited_key_ids': [me],
    };
    final roster = [...prior, pending];
    expect(validLaterGroupInvite(g, roster, proposal, me), isTrue);
    for (final wrong in [
      {...proposal, 'actor_key_id': other},
      {...proposal, 'invited_key_ids': [other]},
      {...proposal, 'invited_key_ids': [me, me]},
      {...proposal, 'invited_key_ids': [me, 'missing']},
      {...proposal, 'created_at_unix_ms': 100},
    ]) {
      expect(validLaterGroupInvite(g, roster, wrong, me), isFalse);
    }
    expect(validLaterGroupInvite(g, [...prior.take(2), pending], proposal, me), isFalse);
    expect(validLaterGroupInvite(g, [...prior, pending.copyWith(
      status: AndroidGroupMemberStatus.active,
    )], proposal, me), isFalse);
  });

  test('verified trust can be revoked locally and stale approval remains invalid', () async {
    await seed(AndroidGroupPolicy.verified);
    final selected = await select();
    final before = await read(owner);
    await db.verifyGroupMember(selected.group, before, trusted: false);
    await db.close();
    await open();
    expect((await read(owner)).trustState, unverified);
    expect((await read(owner)).updatedAtUnixMs, before.updatedAtUnixMs);
    await expectLater(db.verifyGroupMember(selected.group, before), throwsStateError);
    await expectLater(stage(selected, 1), throwsStateError);
    await db.verifyGroupMember(selected.group, await read(owner));
    expect((await read(owner)).trustState, verified);
  });

  test('verification prompt cannot resurrect a removed member', () async {
    await seed(AndroidGroupPolicy.verified);
    final selected = await select();
    final old = await read(other);
    await db.upsertGroupMember(old.copyWith(status: removed));
    await expectLater(
      db.verifyGroupMember(selected.group, old),
      throwsStateError,
    );
    expect((await read(other)).status, removed);
    expect((await read(other)).trustState, unverified);
  });
  test(
    'revoking last trusted recipient blocks text and file until reverified',
    () async {
      await seed(AndroidGroupPolicy.verified);
      final selected = await select();
      await db.upsertGroupMember(member(owner, trust: unverified));
      await expectLater(stage(selected, 1), throwsStateError);
      await expectLater(stage(selected, 3), throwsStateError);
      await expectUnsent();
      await db.close();
      await open();
      await expectLater(select(), throwsStateError);
      await db.verifyGroupMember(selected.group, await read(owner));
      await stage(await select(), 3);
      expect((await db.getPendingEnvelopes()).length, 3);
    },
  );

  for (final pending in [false, true]) {
    for (final kind in ['group_text', 'group_file']) {
      for (final revoke in [false, true]) {
        test(
          '$kind pending=$pending revoke=$revoke protects offline publication',
          () async {
            await seed(AndroidGroupPolicy.verified);
            final selected = await select();
            final bytes = <int>[];
            var published = false;
            final draft = await AndroidGroupSealWriter.open(
              uri: pending
                  ? 'content://media/external/downloads/42'
                  : 'file:///test',
              privateDirectory: db.privateSealDirectory,
              write: (chunk) async => bytes.addAll(chunk),
              check: selected.checkSession,
            );
            try {
              final size =
                  await draft.append('HEADER\n') + await draft.append('AQID\n');
              expect(bytes.isNotEmpty, pending);
              if (revoke) {
                await db.upsertGroupMember(member(owner, trust: unverified));
              }
              final operation = db.publishGroupSeal(
                audience: selected,
                publish: () async {
                  await draft.publish(size);
                  published = true;
                  return AndroidSealedEnvelopeRecord(
                    envelopeId: 'sealed',
                    kind: kind,
                    recipientKeyId: id,
                    recipientDisplayName: 'group',
                    createdAtUnixMs: 100,
                    messageCounter: 1,
                    payloadSize: 3,
                    envelopeSize: size,
                    path: 'test',
                  );
                },
              );
              if (revoke) {
                await expectLater(operation, throwsStateError);
                expect(published, isFalse);
                if (!pending) expect(bytes, isEmpty);
                expect(await db.getSealedEnvelopes(), isEmpty);
              } else {
                await operation;
                expect(published, isTrue);
                expect(ascii.decode(bytes), 'HEADER\nAQID\n');
                expect((await db.getSealedEnvelopes()).single.kind, kind);
              }
            } finally {
              await draft.close();
            }
            expect(dir.listSync().whereType<Directory>(), isEmpty);
          },
        );
      }
    }
  }
}
