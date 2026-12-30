import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:path/path.dart' as p;
import 'package:sqflite_sqlcipher/sqflite.dart';

import 'android_chat_store.dart';
import 'android_mailbox_reliability.dart';

/// The exact roster used to encrypt a new message. Existing outbox retries
/// keep their previously committed recipients.
class AndroidGroupAudience {
  AndroidGroupAudience({
    required this.group,
    required List<AndroidGroupMemberRecord> members,
    required this.selfKeyId,
    required this.sessionCurrent,
  }) : members = List.unmodifiable(members) {
    checkSession();
    final keys = <String>{};
    for (final m in members) {
      if (m.groupId != group.groupId || m.keyId.isEmpty || !keys.add(m.keyId)) {
        changed();
      }
    }
    if (!members.any((m) => m.keyId == selfKeyId && m.isActive)) {
      throw StateError('你尚未加入该群，不能发送群消息。');
    }
    recipients = List.unmodifiable(
      members.where(
        (m) =>
            m.keyId != selfKeyId &&
            m.isActive &&
            (group.policy != AndroidGroupPolicy.verified || m.isLocallyTrusted),
      ),
    );
    if (recipients.isEmpty) throw StateError('该群没有可投递的活跃成员。');
    if (recipients.any((m) => m.contactJson.trim().isEmpty)) {
      throw StateError('群成员的联系人资料不完整，请更新群成员后重试。');
    }
    if (recipients.length > 1024) throw StateError('群组可投递收件人超过 1024 人资源上限。');
  }

  final AndroidGroupRecord group;
  final List<AndroidGroupMemberRecord> members;
  final String selfKeyId;
  final bool Function() sessionCurrent;
  late final List<AndroidGroupMemberRecord> recipients;

  Never changed() => throw StateError('群组、成员或身份已变化，请重新确认收件人。');

  void checkSession() {
    if (!sessionCurrent() ||
        !group.isActive ||
        group.groupId.isEmpty ||
        !AndroidGroupPolicy.values.contains(group.policy) ||
        selfKeyId.isEmpty) {
      changed();
    }
  }

  /// Use the same transaction as outbox insertion or final publication.
  /// Only local trust matters in a verified group. A name edit alone does
  /// not replace a contact or a member's public key.
  Future<void> verify(Transaction txn) async {
    checkSession();
    final args = [group.groupId];
    final batch = txn.batch()
      ..query('groups', where: 'group_id = ?', whereArgs: args)
      ..query('group_members', where: 'group_id = ?', whereArgs: args);
    final rows = await batch.commit();
    final groups = (rows[0] as List).cast<Map<String, Object?>>();
    final roster = (rows[1] as List).cast<Map<String, Object?>>();
    if (groups.length != 1 ||
        groups.single['is_active'] != 1 ||
        groups.single['created_at_unix_ms'] != group.createdAtUnixMs ||
        groups.single['owner_key_id'] != group.ownerKeyId ||
        groups.single['epoch'] != group.epoch ||
        groups.single['policy'] != group.policy ||
        roster.length != members.length) {
      changed();
    }
    final selected = {for (final member in members) member.keyId: member};
    for (final row in roster) {
      final m = selected.remove(row['key_id']);
      if (m == null ||
          row['role'] != m.role ||
          row['status'] != m.status ||
          row['contact_json'] != m.contactJson ||
          row['joined_at_unix_ms'] != m.joinedAtUnixMs ||
          (group.policy == AndroidGroupPolicy.verified &&
              row['trust_state'] != m.trustState)) {
        changed();
      }
    }
    if (selected.isNotEmpty) changed();
    checkSession();
  }
}

typedef AndroidGroupControlTarget = ({
  String envelopeId,
  String recipientKeyId,
  String recipientContactJson,
});

/// Validate the locally signed proposal against the roster at the point of
/// commit. Reserving counters and encrypting outside SQLite can let another
/// transport advance the epoch or revoke local trust before staging.
Future<void> verifyOutboundGroupControl(
  Transaction txn,
  AndroidGroupRecord group,
  List<AndroidGroupMemberRecord> members,
  AndroidGroupEventRecord event,
  Iterable<AndroidGroupControlTarget> children,
) => _validateGroupTransition(txn, group, members, event, children, null);

/// The envelope and signed payload have already been verified by the importer.
/// Recheck their proposed changes under the same lock as the replay counter,
/// receipt, message and roster. Never let an older transport restore members.
Future<void> verifyInboundGroupControl(
  Transaction txn,
  AndroidGroupRecord group,
  List<AndroidGroupMemberRecord> members,
  AndroidGroupEventRecord event,
  String recipient,
) async {
  try {
    await _validateGroupTransition(
      txn,
      group,
      members,
      event,
      const [],
      recipient,
    );
  } on FormatException {
    throw const AndroidInvalidEnvelopePayloadException('群事件载荷格式无效。');
  } on TypeError {
    throw const AndroidInvalidEnvelopePayloadException('群事件字段类型无效。');
  }
}

// A new invitee receives an owner-signed snapshot, never a copy of the
// owner's local trust decisions. Existing devices still enforce epoch + 1.
bool validLaterGroupInvite(AndroidGroupRecord group,
    Iterable<AndroidGroupMemberRecord> members, Map proposal, String recipient) {
  final added = proposal['invited_key_ids'];
  final owner = group.ownerKeyId;
  if (proposal['type'] != 'group_invite' || proposal['actor_key_id'] != owner ||
      group.epoch <= 1 || !group.isActive || group.name.trim().isEmpty ||
      group.createdAtUnixMs <= 0 || group.createdAtUnixMs > group.updatedAtUnixMs ||
      group.updatedAtUnixMs != proposal['created_at_unix_ms'] ||
      added is! List || !added.contains(recipient)) {
    return false;
  }
  final keys = added.toSet();
  if (keys.length != added.length ||
      androidGroupShouldAutoDissolveForMembers(members.where((m) => !keys.contains(m.keyId)))) {
    return false;
  }
  final trust = group.policy == AndroidGroupPolicy.consensus
      ? AndroidGroupTrustState.consensusPending : AndroidGroupTrustState.inviter;
  for (final m in members) {
    if (m.keyId == owner) {
      if (!m.isOwner || !m.isActive || m.invitedByKeyId != null ||
          m.joinedAtUnixMs != group.createdAtUnixMs) {
        return false;
      }
    } else if (m.invitedByKeyId != owner) {
      return false;
    }
    if (keys.remove(m.keyId) && (m.isOwner || !m.isPending ||
        m.joinedAtUnixMs != null || m.updatedAtUnixMs != group.updatedAtUnixMs ||
        m.trustState != trust)) {
      return false;
    }
  }
  return keys.isEmpty;
}

Future<void> _validateGroupTransition(
  Transaction txn,
  AndroidGroupRecord group,
  List<AndroidGroupMemberRecord> members,
  AndroidGroupEventRecord event,
  Iterable<AndroidGroupControlTarget> children,
  String? recipient,
) async {
  final inbound = recipient != null;
  Never reject() {
    if (inbound) {
      throw const AndroidInvalidEnvelopePayloadException(
        '入站群事件与已提交成员、权限或版本不一致。',
      );
    }
    throw StateError('群事件或收件人与当前群状态不一致，请刷新后重试。');
  }

  final actor = event.actorKeyId;
  final owner = group.ownerKeyId;
  final type = event.type;
  final consensus = group.policy == AndroidGroupPolicy.consensus;
  // Independent invitees can accept the same invitation concurrently.
  // For such siblings, only the incoming actor may advance in this write.
  final parallelActors = <String>{};
  final proposal = jsonDecode(event.payloadJson);
  final metadata = group.toJson();
  if (proposal is! Map ||
      proposal['version'] != 1 ||
      proposal['event_id'] != event.eventId ||
      proposal['type'] != type ||
      proposal['actor_key_id'] != actor ||
      proposal['created_at_unix_ms'] != event.createdAtUnixMs ||
      proposal['signature'] != event.signature ||
      event.signature.isEmpty ||
      proposal['group'] is! Map ||
      (proposal['group'] as Map).length != metadata.length ||
      metadata.entries.any(
        (e) =>
            !proposal['group'].containsKey(e.key) ||
            (proposal['group'][e.key] != e.value &&
                !(inbound &&
                    type == 'member_accepted' &&
                    e.key == 'updated_at_unix_ms' &&
                    proposal['group'][e.key] is int &&
                    proposal['group'][e.key] == event.createdAtUnixMs &&
                    (proposal['group'][e.key] as int) < group.updatedAtUnixMs)),
      ) ||
      !AndroidGroupPolicy.values.contains(group.policy) ||
      actor.trim().isEmpty ||
      owner.trim().isEmpty) {
    reject();
  }
  final signed = proposal['members'];
  if (signed is! List || signed.length != members.length) reject();
  final proposed = <String, AndroidGroupMemberRecord>{};
  for (final item in signed) {
    if (item is! Map) reject();
    final member = AndroidGroupMemberRecord.fromJson(item);
    if (member.keyId.trim().isEmpty ||
        member.groupId != group.groupId ||
        member.isOwner != (member.keyId == owner) ||
        proposed.containsKey(member.keyId) ||
        item['role'] != member.role ||
        item['status'] != member.status ||
        item['trust_state'] != member.trustState) {
      reject();
    }
    proposed[member.keyId] = member;
  }

  final args = [group.groupId];
  final batch = txn.batch()
    ..query('groups', where: 'group_id = ?', whereArgs: args)
    ..query('group_members', where: 'group_id = ?', whereArgs: args);
  final rows = await batch.commit();
  final groups = (rows[0] as List).cast<Map<String, Object?>>();
  final prior = <String, AndroidGroupMemberRecord>{
    for (final row in (rows[1] as List).cast<Map<String, Object?>>())
      row['key_id'] as String: AndroidGroupMemberRecord.fromJson(row),
  };
  final creating = groups.isEmpty;
  final laterInvite = creating && inbound &&
      validLaterGroupInvite(group, proposed.values, proposal, recipient);
  final before = prior[actor];
  final after = proposed[actor];
  final removed = type == 'member_removed' ? proposal['target_key_id'] : null;
  final candidate = type == 'member_endorsed'
      ? proposal['candidate_key_id']
      : null;
  if (creating) {
    if (prior.isNotEmpty ||
        type != 'group_invite' ||
        (group.epoch != 1 && !laterInvite) ||
        actor != owner ||
        after?.isActive != true ||
        !group.isActive ||
        androidGroupShouldAutoDissolveForMembers(proposed.values)) {
      reject();
    }
  } else {
    final old = AndroidGroupRecord.fromJson(groups.single);
    if (inbound && type == 'member_accepted' && old.epoch == group.epoch) {
      final siblings = await txn.query(
        'group_events',
        columns: ['actor_key_id', 'event_type'],
        where: "group_id = ? AND epoch = ? AND event_type <> 'group_message'",
        whereArgs: [group.groupId, group.epoch],
      );
      for (final row in siblings) {
        if (row['event_type'] != 'member_accepted' || row['actor_key_id'] == actor) {
          reject();
        }
        parallelActors.add(row['actor_key_id'] as String);
      }
    }
    if (inbound &&
        proposal['group']['updated_at_unix_ms'] != group.updatedAtUnixMs &&
        (parallelActors.isEmpty ||
            group.updatedAtUnixMs != old.updatedAtUnixMs)) {
      reject();
    }
    if (!old.isActive ||
        old.policy != group.policy ||
        old.ownerKeyId != owner ||
        old.createdAtUnixMs != group.createdAtUnixMs ||
        (old.epoch + 1 != group.epoch && parallelActors.isEmpty) ||
        (old.name != group.name && type != 'group_renamed') ||
        (old.avatarSeed != group.avatarSeed &&
            type != 'group_avatar_updated') ||
        before == null ||
        after == null ||
        !proposed.keys.toSet().containsAll(prior.keys)) {
      reject();
    }
    switch (type) {
      case 'group_invite':
      case 'group_renamed':
      case 'group_avatar_updated':
      case 'member_removed':
        if (actor != owner || !before.isOwner || !before.isActive) reject();
        if (type == 'group_invite' && proposed.length == prior.length) reject();
        if (type == 'member_removed' &&
            (removed is! String ||
                removed == owner ||
                prior[removed] == null ||
                !androidGroupMembershipCountsTowardMinimum(prior[removed]!) ||
                proposed[removed]?.status !=
                    AndroidGroupMemberStatus.removed)) {
          reject();
        }
      case 'member_left':
        if (!androidGroupMembershipCountsTowardMinimum(before) ||
            after.status != AndroidGroupMemberStatus.left) {
          reject();
        }
      case 'member_accepted':
        if (!before.isPending ||
            !(consensus ? after.isAccepted : after.isActive)) {
          reject();
        }
      case 'member_endorsed':
        final vote = proposal['endorsement'];
        if (!consensus ||
            !before.isActive ||
            candidate is! String ||
            candidate == actor ||
            prior[candidate]?.isAccepted != true ||
            vote is! Map ||
            vote['version'] != 1 ||
            vote['group_id'] != group.groupId ||
            vote['candidate_key_id'] != candidate ||
            vote['endorser_key_id'] != actor ||
            vote['epoch'] != group.epoch ||
            vote['created_at_unix_ms'] != event.createdAtUnixMs ||
            vote['signature'] is! String ||
            vote['signature'] == '') {
          reject();
        }
      default:
        reject();
    }
    final departing = type == 'member_left' || type == 'member_removed';
    final dissolve =
        departing && androidGroupShouldAutoDissolveForMembers(proposed.values);
    if (group.isActive == dissolve) reject();
  }

  final targets = <String, String>{};
  final seen = <String>{};
  for (final stored in members) {
    if (!seen.add(stored.keyId)) reject();
    final key = stored.keyId;
    final next = proposed[key];
    if (next == null) reject();
    final old = prior[key];
    if (old == null) {
      if (type != 'group_invite' ||
          (!laterInvite && key != owner && (!next.isPending || next.invitedByKeyId != owner))) {
        reject();
      }
    } else {
      final changedStatus =
          (parallelActors.contains(key) &&
              next.isPending &&
              (old.isActive || old.isAccepted)) ||
          key == removed ||
          (actor == key &&
              (type == 'member_left' || type == 'member_accepted'));
      if (old.role != next.role ||
          old.contactJson != next.contactJson ||
          old.invitedByKeyId != next.invitedByKeyId ||
          (!changedStatus &&
              (old.status != next.status ||
                  (!inbound &&
                      (old.joinedAtUnixMs != next.joinedAtUnixMs ||
                          old.trustState != next.trustState ||
                          old.updatedAtUnixMs != next.updatedAtUnixMs))))) {
        reject();
      }
    }
    // Consensus admission is computed by the sender from verified historical
    // endorsements after signing. It can only advance an accepted candidate.
    final admitted = consensus && next.isAccepted && stored.isActive;
    final localVote =
        consensus &&
        key == candidate &&
        stored.trustState == AndroidGroupTrustState.verified;
    if (stored.contactJson != next.contactJson ||
        stored.displayName != next.displayName ||
        stored.role != next.role ||
        stored.invitedByKeyId != next.invitedByKeyId ||
        (!admitted &&
            ((stored.status != next.status &&
                    !(parallelActors.contains(key) &&
                        next.isPending &&
                        old?.status == stored.status)) ||
                (!inbound &&
                    (stored.joinedAtUnixMs != next.joinedAtUnixMs ||
                        stored.updatedAtUnixMs != next.updatedAtUnixMs ||
                        (!localVote &&
                            stored.trustState != next.trustState)))))) {
      reject();
    }
    if (androidGroupMemberShouldReceiveMembershipControl(next, actor) ||
        key == removed) {
      final contact = jsonDecode(next.contactJson);
      if (contact is! Map || contact['key_id'] != key) reject();
      targets[key] = next.contactJson;
    }
  }
  if (recipient != null) {
    if (!targets.containsKey(recipient)) reject();
    return;
  }
  final ids = <String>{};
  for (final child in children) {
    if (child.envelopeId.trim().isEmpty ||
        !ids.add(child.envelopeId) ||
        targets.remove(child.recipientKeyId) != child.recipientContactJson) {
      reject();
    }
  }
  if (targets.isNotEmpty) reject();
}

/// MediaStore downloads are created with IS_PENDING. Older Android versions
/// expose the first write, so defer those bytes in private storage instead.
class AndroidGroupSealWriter {
  AndroidGroupSealWriter._(this._write, this._check, this._temp, this._draft);

  static Future<AndroidGroupSealWriter> open({
    required String uri,
    required String privateDirectory,
    required Future<void> Function(Uint8List) write,
    required void Function() check,
  }) async {
    check();
    if (RegExp(r'^content://media/external(?:_primary)?/downloads/[0-9]+$')
        .hasMatch(uri)) {
      return AndroidGroupSealWriter._(write, check, null, null);
    }
    final folder = await Directory(privateDirectory).createTemp('group-seal-');
    try {
      final draft = await File(p.join(folder.path, 'payload'))
          .open(mode: FileMode.write);
      return AndroidGroupSealWriter._(write, check, folder, draft);
    } catch (_) {
      await folder.delete(recursive: true);
      rethrow;
    }
  }

  final Future<void> Function(Uint8List) _write;
  final void Function() _check;
  final Directory? _temp;
  final RandomAccessFile? _draft;

  Future<int> append(String line) async {
    _check();
    final bytes = Uint8List.fromList(ascii.encode(line));
    final draft = _draft;
    if (draft == null) {
      await _write(bytes);
    } else {
      await draft.writeFrom(bytes);
    }
    return bytes.length;
  }

  /// Called after verifying the complete audience under the SQLite lock.
  Future<void> publish(int expected) async {
    _check();
    final draft = _draft;
    if (draft == null) return;
    if (await draft.length() != expected) throw StateError('群组密封文件长度不一致。');
    await draft.setPosition(0);
    var copied = 0;
    while (copied < expected) {
      final part = await draft.read(1024 * 1024);
      _check();
      if (part.isEmpty || copied + part.length > expected) {
        throw StateError('群组密封文件长度不一致。');
      }
      await _write(part);
      copied += part.length;
    }
    _check();
  }

  Future<void> close() async {
    try {
      await _draft?.close();
    } finally {
      await _temp?.delete(recursive: true);
    }
  }
}
