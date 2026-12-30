import 'dart:convert';
import 'dart:collection';
import 'dart:math';

import 'package:crypto/crypto.dart' as crypto;

import 'android_relay_ha_client.dart';
import 'envelope_native.dart';

class AndroidMultiDeviceRejected extends FormatException {
  const AndroidMultiDeviceRejected(this.reasonCode, String detail)
    : super(detail);
  final String reasonCode;
}

typedef MultiDeviceNative = Map<String, Object?> Function(Map<String, Object?>);
typedef MultiDeviceRequest = Future<Map<String, Object?>> Function(
  String path,
  String kind,
  Map<String, Object?> body,
  String identityJson,
  String actorId,
  String method, {
  String? operationId,
});

Map<String, Object?> multiDeviceMap(Object? value) {
  if (value is! Map) {
    throw const FormatException('Expected multi-device object');
  }
  return value.cast<String, Object?>();
}

/// Local pin for an already sealed child. A contact key alone does not
/// distinguish successive authorizations of that key.
String multiDeviceBinding(Map<String, Object?> certificate) {
  final device = certificate['device_id'];
  final generation = certificate['generation'];
  final owner = multiDeviceMap(certificate['root_contact'])['key_id'];
  final target = multiDeviceMap(certificate['device_contact'])['key_id'];
  if (device is! String || device.isEmpty || generation is! int ||
      generation < 1 || owner is! String || owner.isEmpty ||
      target is! String || target.isEmpty) {
    throw const FormatException('Invalid recipient device generation');
  }
  return jsonEncode([owner, target, device, generation]);
}

String multiDeviceId() {
  final random = Random.secure();
  return List.generate(
    16,
    (_) => random.nextInt(256).toRadixString(16).padLeft(2, '0'),
  ).join();
}

String multiDeviceCanonical(Object? value) {
  Object? normalize(Object? item) {
    if (item is Map) {
      return SplayTreeMap<String, Object?>.from({
        for (final entry in item.entries)
          entry.key.toString(): normalize(entry.value),
      });
    }
    if (item is List) return item.map(normalize).toList();
    return item;
  }

  return jsonEncode(normalize(value));
}

String multiDeviceContactStamp(Map<String, Object?> item) {
  final revision = item['revision'];
  final author = item['author_device_id'];
  if (revision is! num ||
      revision.toInt() != revision ||
      revision <= 0 ||
      revision > 9007199254740991 ||
      author is! String ||
      author.isEmpty) {
    throw const FormatException('Invalid contact logical revision');
  }
  return '${revision.toInt().toString().padLeft(20, '0')}:$author';
}

Map<String, Object?> normalizeMultiDeviceContact(Map<String, Object?> item) {
  multiDeviceContactStamp(item);
  if (item['deleted'] != null && item['deleted'] is! bool) {
    throw const FormatException('Contact deleted flag must be boolean');
  }
  return {
    'contact': multiDeviceMap(item['contact']),
    'remark': item['remark'],
    'revision': (item['revision'] as num).toInt(),
    'author_device_id': item['author_device_id'],
    'deleted': item['deleted'] ?? false,
  };
}

void requireMultiDevicePeer(String localAccountId, String peerAccountId) {
  if (localAccountId == peerAccountId) {
    throw const FormatException('不能将本账户添加为联系人。');
  }
}

final _qualifiedReadId = RegExp(r'^[0-9a-fA-F]{32}:[0-9a-fA-F]{32}$');

bool isMultiDeviceReadId(String id, String account) =>
    _qualifiedReadId.hasMatch(id) && !id.startsWith('$account:');

Map<String, Object?> readSyncObservation(
  String type,
  String envelopeId,
  Map<String, Object?> event,
) {
  final ids = multiDeviceReadIds(event, event['sender_account_id'] as String)
      .toList()..sort();
  return {
    'type': type,
    'envelope_id': envelopeId,
    'logical_message_id': event['logical_message_id'],
    'read_count': ids.length,
    'read_set_sha256': crypto.sha256.convert(utf8.encode(ids.join('\n'))).toString(),
  };
}

List<String> multiDeviceReadIds(Map<String, Object?> event, String account) {
  final ids = multiDeviceMap(event['payload'])['read_ids'];
  if (event['sender_account_id'] != account ||
      event['recipient_account_id'] != account ||
      event['conversation_id'] != account ||
      ids is! List ||
      ids.isEmpty ||
      ids.length > 128 ||
      ids.any((id) => id is! String || !isMultiDeviceReadId(id, account)) ||
      ids.toSet().length != ids.length) {
    throw const AndroidMultiDeviceRejected(
      'invalid_read_sync',
      'Invalid account or read synchronization IDs',
    );
  }
  return ids.cast<String>();
}

void validateMultiDeviceApplicationEvent(
  Map<String, Object?> event,
  String localAccountId, {
  Set<String>? authorizedContactAuthors,
}) {
  final payload = multiDeviceMap(event['payload']);
  if(event['event_kind']=='account_group_v1'){
    final action=multiDeviceMap(payload['action']);
    final pair=[event['sender_account_id'] as String,localAccountId]..sort();
    if(action['actor']!=event['sender_account_id']||action['id']!=event['logical_message_id']||
        event['recipient_account_id']!=localAccountId||event['conversation_id']!='account:${pair.join(':')}'){
      throw const AndroidMultiDeviceRejected('invalid_group_actor','Invalid group recipient or author');
    }
  } else if (event['event_kind'] == 'chat_text' || event['event_kind']=='chat_file') {
    final text = payload['text'];
    final peer = payload['peer_account_contact'];
    final accounts = [
      event['sender_account_id'] as String,
      event['recipient_account_id'] as String,
    ]..sort();
    if (accounts.first == accounts.last ||
        event['conversation_id'] != 'account:${accounts.join(':')}' ||
        text is! String ||
        text.trim().isEmpty ||
        peer is! Map ||
        peer['key_id'] != event['recipient_account_id']) {
      throw const AndroidMultiDeviceRejected(
        'invalid_chat_payload',
        'Private chat conversation, recipient contact or text is invalid',
      );
    }
  } else if (event['event_kind'] == 'read_sync') {
    multiDeviceReadIds(event, localAccountId);
  } else if (event['event_kind'] == 'contact_sync') {
    if (event['sender_account_id'] != localAccountId ||
        event['recipient_account_id'] != localAccountId ||
        event['conversation_id'] != localAccountId ||
        payload['contacts'] is! List) {
      throw const AndroidMultiDeviceRejected(
        'invalid_contact_sync',
        'Contact synchronization audience or conversation is invalid',
      );
    }
    for (final raw in payload['contacts'] as List) {
      final entry = multiDeviceMap(raw);
      if (multiDeviceMap(entry['contact'])['key_id'] == localAccountId) {
        continue;
      }
      final item = normalizeMultiDeviceContact(entry);
      multiDeviceContactStamp(item);
      if (authorizedContactAuthors != null &&
          !authorizedContactAuthors.contains(item['author_device_id'])) {
        throw const AndroidMultiDeviceRejected(
          'invalid_contact_author',
          'Contact revision author is not an authorized account device',
        );
      }
      if (item['remark'] != null && item['remark'] is! String) {
        throw const AndroidMultiDeviceRejected(
          'invalid_contact_sync',
          'Contact remark must be text',
        );
      }
    }
  } else {
    throw const AndroidMultiDeviceRejected(
      'unsupported_event',
      'Unsupported multi-device event kind',
    );
  }
}

/// Stored only through Android Keystore encrypted storage. Linked devices have
/// no root_identity_json; daily HA operations always use the independent device.
class AndroidMultiDeviceState {
  AndroidMultiDeviceState({
    required this.deviceIdentityJson,
    required this.pairingRequest,
    this.rootIdentityJson,
    this.certificate,
    this.roster,
    Map<String, Map<String, Object?>>? rosters,
    this.publishedVersion = '0',
    this.pendingPublishOperationId,
    this.publishedRosterVersion = 0,
    this.pendingApproval,
  }) : rosters = rosters ?? {};

  final String deviceIdentityJson;
  final Map<String, Object?> pairingRequest;
  final String? rootIdentityJson;
  Map<String, Object?>? certificate;
  Map<String, Object?>? roster;
  final Map<String, Map<String, Object?>> rosters;
  String publishedVersion;
  String? pendingPublishOperationId;
  int publishedRosterVersion;
  Map<String, Object?>? pendingApproval;
  bool _unsavedWatermark = false;
  bool get isBound => certificate != null && roster != null;
  bool get isPrimary => rootIdentityJson != null;
  Map<String, Object?> get accountContact =>
      multiDeviceMap(certificate?['root_contact']);
  String get accountKeyId => accountContact['key_id'] as String;
  String get deviceKeyId =>
      multiDeviceMap(pairingRequest['device_contact'])['key_id'] as String;
  String get deviceId => pairingRequest['device_id'] as String;

  String toJson() => jsonEncode({
    'version': 1,
    'device_identity_json': deviceIdentityJson,
    'pairing_request': pairingRequest,
    if (rootIdentityJson != null) 'root_identity_json': rootIdentityJson,
    'certificate': certificate,
    'roster': roster,
    'rosters': rosters,
    'published_version': publishedVersion,
    'pending_publish_operation_id': pendingPublishOperationId,
    'published_roster_version': publishedRosterVersion,
    'pending_approval': pendingApproval,
  });

  factory AndroidMultiDeviceState.fromJson(String text) {
    final value = multiDeviceMap(jsonDecode(text));
    if (value['version'] != 1) {
      throw const FormatException('Unsupported device state');
    }
    return AndroidMultiDeviceState(
      deviceIdentityJson: value['device_identity_json'] as String,
      pairingRequest: multiDeviceMap(value['pairing_request']),
      rootIdentityJson: value['root_identity_json'] as String?,
      certificate: value['certificate'] == null
          ? null
          : multiDeviceMap(value['certificate']),
      roster: value['roster'] == null ? null : multiDeviceMap(value['roster']),
      rosters: {
        for (final entry in multiDeviceMap(value['rosters'] ?? {}).entries)
          entry.key: multiDeviceMap(entry.value),
      },
      publishedVersion: value['published_version'] as String? ?? '0',
      pendingPublishOperationId:
          value['pending_publish_operation_id'] as String?,
      publishedRosterVersion:
          (value['published_roster_version'] as num?)?.toInt() ?? 0,
      pendingApproval: value['pending_approval'] == null
          ? null
          : multiDeviceMap(value['pending_approval']),
    );
  }
}

class AndroidMultiDevice {
  AndroidMultiDevice({
    required this.state,
    required this.native,
    required this.request,
    required this.save,
    int Function()? clock,
  }) : clock = clock ?? (() => DateTime.now().millisecondsSinceEpoch);
  final AndroidMultiDeviceState state;
  final MultiDeviceNative native;
  final MultiDeviceRequest request;
  final Future<void> Function(AndroidMultiDeviceState) save;
  final int Function() clock;

  Map<String, Object?> command(String op, Map<String, Object?> fields) =>
      native({'op': op, ...fields, 'now_unix_ms': clock()});

  Map<String, Object?> readSyncEvent(List<String> ids) {
    final event = <String, Object?>{
      'version': 1,
      'logical_message_id': multiDeviceId(),
      'conversation_id': state.accountKeyId,
      'sender_account_id': state.accountKeyId,
      'recipient_account_id': state.accountKeyId,
      'sender_device_id': state.deviceId,
      'sender_device_generation': state.certificate!['generation'],
      'event_kind': 'read_sync',
      'created_at_unix_ms': clock(),
      'payload': {'read_ids': List<String>.unmodifiable(ids)},
    };
    validateMultiDeviceApplicationEvent(event, state.accountKeyId);
    return event;
  }

  static AndroidMultiDeviceState generate({
    required MultiDeviceNative native,
    required String displayName,
    String? rootIdentityJson,
    int? now,
  }) {
    final generated = native({
      'op': 'generate_device',
      'display_name': displayName,
      'device_id': multiDeviceId(),
      'generation': 1,
      'now_unix_ms': now ?? DateTime.now().millisecondsSinceEpoch,
      'pairing_ttl_seconds': 600,
    });
    return AndroidMultiDeviceState(
      deviceIdentityJson: generated['identity_json'] as String,
      pairingRequest: multiDeviceMap(generated['pairing_request']),
      rootIdentityJson: rootIdentityJson,
    );
  }

  Future<void> initializePrimary() async {
    if (state.isBound) {
      try {
        await publish();
        return;
      } on RelayHaException catch (error) {
        if (error.code != 'OBJECT_VERSION_CONFLICT') rethrow;
        // Another root manager changed the directory. Rebase the same device
        // on the latest signed roster; never silently discard their changes.
        state.roster = null;
        state.pendingPublishOperationId = null;
        state.publishedRosterVersion = 0;
        await save(state);
      }
    }
    if (state.certificate == null) {
      final cert = command('authorize_device', {
        'root_identity_json': state.rootIdentityJson,
        'pairing_request': state.pairingRequest,
        'confirmed_challenge': state.pairingRequest['challenge'],
        'certificate_expires_at_unix_ms':
            clock() + const Duration(days: 365).inMilliseconds,
      });
      state.certificate = multiDeviceMap(cert['certificate']);
      await save(state);
    }
    Map<String, Object?>? prior;
    try {
      final existing = await request(
        'v2/accounts/devices/lookup',
        'lookup_device_roster',
        {'owner_key_id': state.accountKeyId},
        state.rootIdentityJson!,
        state.accountKeyId,
        'POST',
      );
      prior = multiDeviceMap(existing['roster']);
      final issuedAt = prior['issued_at_unix_ms'];
      if (issuedAt is! int ||
          issuedAt > clock() + const Duration(minutes: 5).inMilliseconds) {
        throw const FormatException('Invalid historical roster issue time');
      }
      native({
        'op': 'verify_roster',
        'roster': prior,
        'expected_root_contact': state.accountContact,
        'min_roster_version': 1,
        'now_unix_ms': issuedAt,
      });
      state.publishedVersion = existing['object_version'] as String;
    } on RelayHaException catch (error) {
      if (!(error.code == 'AUTH_FAILED' &&
          [
            'NOT_REGISTERED',
            'DEVICE_ROSTER_NOT_FOUND',
          ].contains(error.reasonCode))) {
        rethrow;
      }
    }
    final oldDevices = prior == null ? <Object?>[] : prior['devices'] as List;
    final expired = oldDevices
        .map(multiDeviceMap)
        .where((item) => (item['expires_at_unix_ms'] as num).toInt() <= clock())
        .toList();
    final expiredIds = expired.map((item) => item['device_id']).toSet();
    state.roster = multiDeviceMap(
      command('create_roster', {
        'root_identity_json': state.rootIdentityJson,
        'roster_version': prior == null
            ? 1
            : (prior['roster_version'] as num).toInt() + 1,
        'devices': [
          for (final raw in oldDevices)
            if (!expiredIds.contains(multiDeviceMap(raw)['device_id']) &&
                multiDeviceMap(raw)['device_id'] != state.deviceId)
              raw,
          state.certificate,
        ],
        'revoked_device_ids': [
          if (prior != null) ...prior['revoked_device_ids'] as List,
          for (final old in expired) old['device_id'],
        ],
        'roster_expires_at_unix_ms':
            clock() + const Duration(days: 365).inMilliseconds,
      })['roster'],
    );
    await persistPendingRoster();
    await publish();
  }

  Future<void> persistPendingRoster() async {
    state.pendingPublishOperationId ??= 'publish-roster-${multiDeviceId()}';
    await save(state);
  }

  Future<void> publish() async {
    if (!state.isPrimary || !state.isBound) {
      throw const FormatException('Primary device required');
    }
    final rosterVersion = (state.roster!['roster_version'] as num).toInt();
    if (state.pendingPublishOperationId == null &&
        state.publishedRosterVersion == rosterVersion) {
      return;
    }
    await persistPendingRoster();
    final oldVersion = state.publishedVersion;
    final oldWatermark = state.publishedRosterVersion;
    final previous = state.rosters[state.accountKeyId];
    final operation = state.pendingPublishOperationId;
    late final Map<String, Object?> response;
    try {
      response = await request(
        'v2/accounts/devices',
        'publish_device_roster',
        {'roster': state.roster, 'expected_version': state.publishedVersion},
        state.rootIdentityJson!,
        state.accountKeyId,
        'PUT',
        operationId: state.pendingPublishOperationId,
      );
    } on RelayHaException catch (error) {
      // A competing manager committed a different edit. Keep the last verified
      // watermark and let the next lookup fetch the winner. A transport error
      // is ambiguous, so retain the exact draft and operation in that case.
      if (error.code == 'OBJECT_VERSION_CONFLICT' &&
          previous != null &&
          previous['roster_version'] == oldWatermark) {
        state.roster = previous;
        state.pendingPublishOperationId = null;
        await save(state);
      }
      rethrow;
    }
    state.publishedVersion = response['object_version'] as String;
    state.pendingPublishOperationId = null;
    state.publishedRosterVersion = rosterVersion;
    state.rosters[state.accountKeyId] = state.roster!;
    try {
      await save(state);
    } catch (error) {
      state.publishedVersion = oldVersion;
      state.publishedRosterVersion = oldWatermark;
      state.pendingPublishOperationId = operation;
      if (previous == null) {
        state.rosters.remove(state.accountKeyId);
      } else {
        state.rosters[state.accountKeyId] = previous;
      }
      rethrow;
    }
  }

  Future<Map<String, Object?>> approve(
    Map<String, Object?> pairing, {
    required String confirmedChallenge,
    required List<Map<String, Object?>> contacts,
    required int snapshotCounter,
  }) async {
    if (!state.isPrimary) {
      throw const FormatException(
        'Only the primary account device can approve',
      );
    }
    final own = await lookup(state.accountContact);
    final candidate = multiDeviceMap(
      command('authorize_device', {
        'root_identity_json': state.rootIdentityJson,
        'pairing_request': pairing,
        'confirmed_challenge': confirmedChallenge,
        'certificate_expires_at_unix_ms':
            clock() + const Duration(days: 365).inMilliseconds,
      })['certificate'],
    );
    final registered = (own['devices'] as List)
        .map(multiDeviceMap)
        .where((item) => item['device_id'] == candidate['device_id'])
        .firstOrNull;
    final cert = registered ?? candidate;
    if (registered == null) {
      final next = command('create_roster', {
        'root_identity_json': state.rootIdentityJson,
        'roster_version': (own['roster_version'] as num).toInt() + 1,
        'devices': [...own['devices'] as List, cert],
        'revoked_device_ids': own['revoked_device_ids'],
        'roster_expires_at_unix_ms':
            clock() + const Duration(days: 365).inMilliseconds,
      });
      state.roster = multiDeviceMap(next['roster']);
      await publish();
    } else {
      // After a lost publication response, reissue a completion package only
      // for the original confirmed request, using the published certificate.
      for (final field in [
        'device_contact',
        'generation',
        'pairing_challenge',
        'pairing_proof',
      ]) {
        if (multiDeviceCanonical(registered[field]) !=
            multiDeviceCanonical(candidate[field])) {
          throw const FormatException(
            'Device ID already belongs to another request',
          );
        }
      }
    }
    final snapshot = command('seal', {
      'device_identity_json': state.deviceIdentityJson,
      'sender_certificate': state.certificate,
      'sender_roster': state.roster,
      'recipient_certificate': cert,
      'recipient_roster': state.roster,
      'message_counter': snapshotCounter,
      'event': {
        'version': 1,
        'logical_message_id': multiDeviceId(),
        'conversation_id': state.accountKeyId,
        'sender_account_id': state.accountKeyId,
        'recipient_account_id': state.accountKeyId,
        'sender_device_id': state.deviceId,
        'sender_device_generation': state.certificate!['generation'],
        'event_kind': 'contact_sync',
        'created_at_unix_ms': clock(),
        'payload': {'contacts': contacts},
      },
    });
    return {
      'kind': 'envelope.device-link',
      'version': 1,
      'pairing_request': pairing,
      'certificate': cert,
      'roster': state.roster,
      'contacts_envelope_b64': snapshot['envelope_b64'],
      'contacts_sender_key_id': state.deviceKeyId,
    };
  }

  Future<void> complete(
    Map<String, Object?> approval,
    void Function(String) validateContact,
  ) async {
    if (state.isBound ||
        state.isPrimary ||
        approval['kind'] != 'envelope.device-link' ||
        approval['version'] != 1 ||
        multiDeviceCanonical(approval['pairing_request']) !=
            multiDeviceCanonical(state.pairingRequest)) {
      throw const FormatException('Approval does not match a pending link');
    }
    final cert = multiDeviceMap(approval['certificate']);
    final contact = multiDeviceMap(cert['root_contact']);
    command('verify_certificate', {
      'certificate': cert,
      'expected_root_contact': contact,
    });
    if (cert['device_id'] != state.deviceId ||
        multiDeviceMap(cert['device_contact'])['key_id'] != state.deviceKeyId ||
        cert['pairing_challenge'] != state.pairingRequest['challenge']) {
      throw const FormatException(
        'Approval belongs to a different device request',
      );
    }
    final roster = multiDeviceMap(approval['roster']);
    command('verify_roster', {
      'roster': roster,
      'expected_root_contact': contact,
      'min_roster_version': 1,
    });
    if (!(roster['devices'] as List).any(
      (item) => multiDeviceCanonical(item) == multiDeviceCanonical(cert),
    )) {
      throw const FormatException(
        'Approval certificate is not an active roster member',
      );
    }
    final response = await request(
      'v2/accounts/devices/lookup',
      'lookup_device_roster',
      {'owner_key_id': contact['key_id']},
      state.deviceIdentityJson,
      state.deviceKeyId,
      'POST',
    );
    final current = multiDeviceMap(response['roster']);
    command('verify_roster', {
      'roster': current,
      'expected_root_contact': contact,
      'min_roster_version': roster['roster_version'],
    });
    _requireConsistentVersion(roster, current);
    if (!(current['devices'] as List).any(
      (item) => multiDeviceCanonical(item) == multiDeviceCanonical(cert),
    )) {
      throw const FormatException('This device approval has been revoked');
    }
    // Reject a missing, damaged or substituted snapshot before binding. A
    // persisted bad package would otherwise block every subsequent pull.
    final opened = _openSnapshot(approval, cert, current);
    final payload = multiDeviceMap(multiDeviceMap(opened['event'])['payload']);
    final accountId = contact['key_id'] as String;
    for (final raw in payload['contacts'] as List) {
      final peer = multiDeviceMap(multiDeviceMap(raw)['contact']);
      if (peer['key_id'] != accountId) validateContact(jsonEncode(peer));
    }
    // Only expose the bound device after its keys and snapshot have been
    // saved. A failed write must leave the original request usable for retry.
    final bound = AndroidMultiDeviceState(
      deviceIdentityJson: state.deviceIdentityJson,
      pairingRequest: state.pairingRequest,
      certificate: cert,
      roster: current,
      rosters: {...state.rosters, accountId: current},
      publishedVersion: response['object_version'] as String,
      publishedRosterVersion: (current['roster_version'] as num).toInt(),
      pendingApproval: approval,
    );
    await save(bound);
    state.certificate = cert;
    state.roster = current;
    state.rosters[accountId] = current;
    state.publishedVersion = bound.publishedVersion;
    state.publishedRosterVersion = bound.publishedRosterVersion;
    state.pendingApproval = approval;
  }

  Map<String, Object?> _openSnapshot(
    Map<String, Object?> approval,
    Map<String, Object?> certificate,
    Map<String, Object?> roster,
  ) {
    final envelopeBase64 = approval['contacts_envelope_b64'];
    final senderKeyId = approval['contacts_sender_key_id'];
    if (envelopeBase64 is! String ||
        envelopeBase64.isEmpty ||
        senderKeyId is! String ||
        senderKeyId == state.deviceKeyId) {
      throw const FormatException('Missing or invalid contact snapshot');
    }
    final sender = (roster['devices'] as List)
        .map(multiDeviceMap)
        .where(
          (cert) =>
              multiDeviceMap(cert['device_contact'])['key_id'] == senderKeyId,
        )
        .firstOrNull;
    if (sender == null) {
      throw const FormatException('Snapshot sender device has been revoked');
    }
    final opened = command('open', {
      'device_identity_json': state.deviceIdentityJson,
      'recipient_certificate': certificate,
      'recipient_roster': roster,
      'sender_certificate': sender,
      'sender_roster': roster,
      'envelope_b64': envelopeBase64,
    });
    final event = multiDeviceMap(opened['event']);
    if (event['event_kind'] != 'contact_sync') {
      throw const FormatException('Expected a contact snapshot');
    }
    validateMultiDeviceApplicationEvent(
      event,
      multiDeviceMap(certificate['root_contact'])['key_id'] as String,
      authorizedContactAuthors: {
        for (final raw in roster['devices'] as List)
          multiDeviceMap(raw)['device_id'] as String,
        ...List<String>.from(roster['revoked_device_ids'] as List),
      },
    );
    return opened;
  }

  Future<void> applyPendingSnapshot(
    Future<void> Function(Map<String, Object?> opened, String envelopeBase64)
    persistBusiness,
  ) async {
    final approval = state.pendingApproval;
    if (approval == null) return;
    final opened = _openSnapshot(approval, state.certificate!, state.roster!);
    await persistBusiness(opened, approval['contacts_envelope_b64'] as String);
    state.pendingApproval = null;
    try {
      await save(state);
    } catch (_) {
      state.pendingApproval = approval;
      rethrow;
    }
  }

  static void _requireConsistentVersion(
    Map<String, Object?>? old,
    Map<String, Object?> roster,
  ) {
    if (old != null &&
        old['roster_version'] == roster['roster_version'] &&
        multiDeviceCanonical(old) != multiDeviceCanonical(roster)) {
      throw const FormatException(
        'Conflicting signed roster at the same version',
      );
    }
  }

  Future<void> _publishPendingRoster() async {
    if (state.isPrimary &&
        (state.pendingPublishOperationId != null ||
            (state.roster != null &&
                (state.roster!['roster_version'] as num).toInt() >
                    state.publishedRosterVersion))) {
      await publish();
    }
  }

  Future<Map<String, Object?>> lookup(Map<String, Object?> contact) async {
    await _publishPendingRoster();
    final response = await _readRoster({'owner_key_id': contact['key_id']});
    return _acceptRoster(contact, response);
  }

  /// A pending child belongs to the original device, not the next member
  /// occupying a similar slot on a later roster. Never reseal on this path.
  Future<bool> retryTargetActive({
    required String deviceKeyId,
    required String accountKeyId,
    required String contactJson,
    required String? binding,
  }) async {
    final pinned = multiDeviceMap(jsonDecode(contactJson));
    if (pinned['key_id'] != deviceKeyId || deviceKeyId == state.deviceKeyId) {
      throw const FormatException('Invalid pending device binding');
    }
    final owner = accountKeyId == state.accountKeyId
        ? state.accountContact
        : multiDeviceMap(state.rosters[accountKeyId]?['root_contact']);
    if (owner['key_id'] != accountKeyId) {
      throw const FormatException('Pending account does not match local root');
    }
    // The sender may itself have been revoked since staging. Its local
    // certificate and the retained identity alone do not prove membership.
    final own = await lookup(state.accountContact);
    if (!(own['devices'] as List).any((c) => _sameJson(c, state.certificate))) {
      return false;
    }
    final current = accountKeyId == state.accountKeyId ? own : await lookup(owner);
    final candidates = (current['devices'] as List).map(multiDeviceMap).where(
      (cert) => multiDeviceMap(cert['device_contact'])['key_id'] == deviceKeyId,
    );
    if (candidates.isEmpty) return false;
    final cert = candidates.single;
    if (binding != null && multiDeviceBinding(cert) != binding) return false;
    if (!_sameJson(cert['device_contact'], pinned) ||
        !_sameJson(cert['root_contact'], owner)) {
      throw const FormatException('Pending device proof changed');
    }
    return true;
  }

  Future<Map<String, Object?>> _readRoster(Map<String, Object?> key) =>
      request(
        'v2/accounts/devices/lookup',
        'lookup_device_roster',
        key,
        state.deviceIdentityJson,
        state.deviceKeyId,
        'POST',
      );

  Future<Map<String, Object?>> _acceptRoster(
    Map<String, Object?> contact,
    Map<String, Object?> response,
  ) async {
    final key = contact['key_id'] as String;
    final roster = multiDeviceMap(response['roster']);
    final own = state.isBound && key == state.accountKeyId;
    final old = own ? state.roster : state.rosters[key];
    command('verify_roster', {
      'roster': roster,
      'expected_root_contact': contact,
      'min_roster_version': old?['roster_version'] ?? 1,
    });
    _requireConsistentVersion(old, roster);
    // Keep checking the current authority and signature for every message.
    // Only skip Android Keystore encryption when nothing changed on disk.
    if (!state._unsavedWatermark &&
        old != null &&
        old['roster_version'] == roster['roster_version'] &&
        (!own ||
            (state.publishedVersion == response['object_version'] &&
                state.publishedRosterVersion == roster['roster_version'] &&
                state.rosters[key] != null))) {
      return roster;
    }
    final objectVersion = own ? response['object_version'] as String : null;
    state.rosters[key] = roster;
    if (own) {
      state.roster = roster;
      state.publishedVersion = objectVersion!;
      state.publishedRosterVersion = (roster['roster_version'] as num).toInt();
    }
    state._unsavedWatermark = true;
    await save(state);
    state._unsavedWatermark = false;
    return roster;
  }

  Future<List<Map<String, Object?>>> sealFanout({
    required Map<String, Object?> peer,
    required Map<String, Object?> event,
    required Future<int> Function() reserveCounter,
    Future<List<int>> Function(int)? reserveBatch,
  }) async {
    requireMultiDevicePeer(state.accountKeyId, peer['key_id'] as String);
    await _publishPendingRoster();
    // Only network reads can overlap. Persist and verify the two watermarks in
    // order so neither update can overwrite a concurrently saved directory.
    final responses = await Future.wait([
      _readRoster({'owner_key_id': state.accountKeyId}),
      _readRoster({'owner_key_id': peer['key_id']}),
    ]);
    final own = await _acceptRoster(state.accountContact, responses.first);
    final recipient = await _acceptRoster(peer, responses.last);
    if ((recipient['devices'] as List).isEmpty) {
      throw const FormatException('No authorized recipient devices');
    }
    final targets = <Map<String, Object?>>[
      for (final cert in recipient['devices'] as List)
        {'certificate': cert, 'roster': recipient},
      for (final cert in own['devices'] as List)
        if (multiDeviceMap(multiDeviceMap(cert)['device_contact'])['key_id'] !=
            state.deviceKeyId)
          {'certificate': cert, 'roster': own},
    ];
    final counters = await reserveBatch?.call(targets.length);
    return [
      for (final (index, target) in targets.indexed)
        sealDeviceChild({
          'device_identity_json': state.deviceIdentityJson,
          'sender_certificate': state.certificate,
          'sender_roster': own,
          'recipient_certificate': target['certificate'],
          'recipient_roster': target['roster'],
          'event': event,
          'message_counter': counters?[index] ?? await reserveCounter(),
        }),
    ];
  }

  // Retain only the local device binding alongside the native result. The
  // socket/mailbox payload remains exactly the sealed envelope returned by FFI.
  Map<String, Object?> sealDeviceChild(Map<String, Object?> request) => {
    ...command('seal', request),
    'local_recipient_binding': multiDeviceBinding(
      multiDeviceMap(request['recipient_certificate']),
    ),
  };

  // Compare all JSON fields, including signatures and numeric types. A
  // version alone does not rule out conflicting signed directory contents.
  static bool _sameJson(Object? a, Object? b) {
    if (a is Map && b is Map) {
      return a.length == b.length &&
          a.keys.every((key) => b.containsKey(key) && _sameJson(a[key], b[key]));
    }
    if (a is List && b is List) {
      if (a.length != b.length) return false;
      for (var i = 0; i < a.length; i++) {
        if (!_sameJson(a[i], b[i])) return false;
      }
      return true;
    }
    return a.runtimeType == b.runtimeType && a == b;
  }

  // Rust open -> verify_participants -> verify_active_certificate validates
  // the entire signed roster, time bounds, pairing proofs and membership.
  // Use that verification once only for fresh, unchanged directories pinned
  // to the exact local roots. Never transfer authorization across messages.
  Map<String, Object?>? _openUnchangedInbox({
    required Map<String, Object?> known,
    required Map<String, Object?> senderRoster,
    required Map<String, Object?> ownResponse,
    required String senderDeviceKeyId,
    required String envelopeBase64,
    required String expectedEnvelopeId,
  }) {
    if (expectedEnvelopeId.isEmpty ||
        !state.isBound ||
        state._unsavedWatermark ||
        state.pendingPublishOperationId != null ||
        state.pendingApproval != null) {
      return null;
    }
    try {
      final own = multiDeviceMap(ownResponse['roster']);
      final localRoot = state.accountContact;
      final certificate = state.certificate!;
      if (ownResponse['object_version'] != state.publishedVersion ||
          state.publishedRosterVersion != own['roster_version'] ||
          !_sameJson(own['root_contact'], localRoot) ||
          !_sameJson(known, senderRoster['root_contact']) ||
          !_sameJson(own, state.roster) ||
          !_sameJson(own, state.rosters[state.accountKeyId]) ||
          !_sameJson(senderRoster, state.rosters[known['key_id']]) ||
          !(own['devices'] as List).any((item) => _sameJson(item, certificate))) {
        return null;
      }
      for (final raw in senderRoster['devices'] as List) {
        final sender = multiDeviceMap(raw);
        if (multiDeviceMap(sender['device_contact'])['key_id'] !=
            senderDeviceKeyId) {
          continue;
        }
        if (!_sameJson(known, sender['root_contact'])) return null;
        final opened = command('open', {
          'device_identity_json': state.deviceIdentityJson,
          'recipient_certificate': certificate,
          'recipient_roster': own,
          'sender_certificate': sender,
          'sender_roster': senderRoster,
          'envelope_b64': envelopeBase64,
        });
        if (opened['envelope_id'] != expectedEnvelopeId ||
            opened['sender_key_id'] != senderDeviceKeyId ||
            opened['recipient_key_id'] != state.deviceKeyId) {
          return null;
        }
        return opened;
      }
    } on EnvelopeNativeException {
      // Re-run the original sequence to distinguish an invalid directory
      // (retryable) from a rejected ciphertext (permanent).
      return null;
    } on FormatException {
      return null;
    } on TypeError {
      return null;
    }
    return null;
  }

  Future<List<Map<String, Object?>>> _readInboxDirectories(
    String senderDeviceKeyId,
  ) async {
    Future<Map<String, Object?>> senderDirectory() async {
      try {
        return await _readRoster({'device_key_id': senderDeviceKeyId});
      } on RelayHaException catch (error) {
        if (error.code == 'AUTH_FAILED' &&
            error.reasonCode == 'UNKNOWN_DEVICE') {
          throw const AndroidMultiDeviceRejected(
            'unknown_sender_device',
            'Sender device is not in the directory',
          );
        }
        rethrow;
      }
    }
    // A known mirror still requires a fresh device lookup. The cached roster
    // is used only to avoid speculatively fetching the same directory twice.
    final possibleMirror = (state.roster!['devices'] as List).any(
      (cert) => multiDeviceMap(multiDeviceMap(cert)['device_contact'])['key_id'] == senderDeviceKeyId,
    );
    return Future.wait([
      senderDirectory(),
      if (!possibleMirror) _readRoster({'owner_key_id': state.accountKeyId}),
    ]);
  }

  // One independent read per envelope. Overlap only the next signed network
  // request with the current SQL commit, never contact lookup, verification,
  // secure-store updates or business effects. This client lives for one drain.
  ({
    String sender,
    String envelope,
    String ciphertext,
    Map<String, Object?>? roster,
    Map<String, Object?>? certificate,
    Stopwatch age,
    Future<List<Map<String, Object?>>> responses,
  })? _inboxRead;

  bool get _canOverlapInboxRead =>
      state.isBound &&
      !state._unsavedWatermark &&
      state.pendingApproval == null &&
      state.pendingPublishOperationId == null &&
      state.publishedRosterVersion == state.roster!['roster_version'];

  void startNextInboxRead(Map<String, Object?> next) {
    final id = next['envelope_id'];
    final sender = next['sender_key_id'];
    final body = next['envelope_b64'];
    final deadline = next['not_after'];
    if (id is! String ||
        id.isEmpty ||
        sender is! String ||
        sender.isEmpty ||
        body is! String ||
        body.isEmpty ||
        deadline is! int ||
        deadline <= clock() ||
        !_canOverlapInboxRead ||
        _inboxRead != null) {
      return;
    }
    final age = Stopwatch()..start();
    final responses = _readInboxDirectories(sender);
    // Attach a listener immediately. open() still awaits the original future
    // and handles failures for this envelope alone. An expired row may skip it.
    responses.ignore();
    _inboxRead = (
      sender: sender,
      envelope: id,
      ciphertext: body,
      roster: state.roster,
      certificate: state.certificate,
      age: age,
      responses: responses,
    );
  }

  Future<Map<String, Object?>> open({
    required String senderDeviceKeyId,
    required String envelopeBase64,
    List<Map<String, Object?>> contacts = const [],
    Future<Map<String, Object?>?> Function(String)? findContact,
    String? expectedEnvelopeId,
    void Function()? onDirectoryRead,
    void Function(int? ageUs, bool used)? onInboxOverlap,
  }) async {
    final pending = _inboxRead;
    _inboxRead = null;
    await _publishPendingRoster();
    // Re-read after a stalled commit or a local authority change. Never reuse
    // a response for a different ciphertext, even for the same sender.
    final sameRequest = pending != null &&
            pending.sender == senderDeviceKeyId &&
            pending.envelope == expectedEnvelopeId &&
            pending.ciphertext == envelopeBase64 &&
            identical(pending.roster, state.roster) &&
            identical(pending.certificate, state.certificate) &&
            _canOverlapInboxRead;
    final age = pending?.age.elapsed;
    final usePending = sameRequest &&
        age != null &&
        age <= const Duration(milliseconds: 40);
    final responses = usePending
        ? await pending.responses
        : await _readInboxDirectories(senderDeviceKeyId);
    onDirectoryRead?.call();
    onInboxOverlap?.call(age?.inMicroseconds, usePending);
    final response = responses.first;
    final candidate = multiDeviceMap(response['roster']);
    final owner = multiDeviceMap(candidate['root_contact']);
    // Look up only the root named by the device directory. The owner ID
    // is an index hint, never a trust anchor. Mirrors need no contact read.
    final keyId = owner['key_id'];
    final local = keyId == state.accountKeyId
        ? state.accountContact
        : contacts.where((c) => c['key_id'] == keyId).firstOrNull;
    final known =
        local ?? (keyId is String ? await findContact?.call(keyId) : null);
    if (known == null || known['key_id'] != keyId) {
      throw const AndroidMultiDeviceRejected(
        'unknown_sender',
        'Sender account is not a known contact',
      );
    }
    final ownResponse = keyId == state.accountKeyId
        ? response
        : responses.length == 2
        ? responses.last
        : null;
    if (expectedEnvelopeId != null && ownResponse != null) {
      final opened = _openUnchangedInbox(
        known: known,
        senderRoster: candidate,
        ownResponse: ownResponse,
        senderDeviceKeyId: senderDeviceKeyId,
        envelopeBase64: envelopeBase64,
        expectedEnvelopeId: expectedEnvelopeId,
      );
      if (opened != null) return opened;
    }
    // Lookup by device already returns the owner's complete, signed directory.
    // Verify it against a local root contact, never against a network-supplied
    // key. A mirror uses this very same version on both sides of open().
    final roster = await _acceptRoster(known, response);
    final own = owner['key_id'] == state.accountKeyId
        ? roster
        : responses.length == 2
        ? await _acceptRoster(state.accountContact, responses.last)
        : await lookup(state.accountContact);
    for (final raw in roster['devices'] as List) {
      final cert = multiDeviceMap(raw);
      if (multiDeviceMap(cert['device_contact'])['key_id'] !=
          senderDeviceKeyId) {
        continue;
      }
      try {
        final opened = command('open', {
          'device_identity_json': state.deviceIdentityJson,
          'recipient_certificate': state.certificate,
          'recipient_roster': own,
          'sender_certificate': cert,
          'sender_roster': roster,
          'envelope_b64': envelopeBase64,
        });
        if (expectedEnvelopeId != null &&
            opened['envelope_id'] != expectedEnvelopeId) {
          throw const AndroidMultiDeviceRejected(
            'envelope_id_mismatch',
            'Authenticated ciphertext ID differs from mailbox binding',
          );
        }
        return opened;
      } on EnvelopeNativeException catch (error) {
        throw AndroidMultiDeviceRejected(
          'ciphertext_rejected',
          error.toString(),
        );
      }
    }
    throw const AndroidMultiDeviceRejected(
      'unauthorized_sender',
      'Sender device is not authorized by a known account',
    );
  }
}
