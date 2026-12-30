part of 'main.dart';

const _accountGroupKind = 'account_group_v1';

extension _DeviceGroups on _EnvelopeHomePageState {
  String get _groupSelf =>
      _multiDeviceState?.accountKeyId ?? _secureIdentity?.keyId ?? '';

  Map<String, Object?> _groupStep(
    List<dynamic> log,
    String actor, {
    Map<String, Object?>? action,
    int? base,
  }) {
    final s = _multiDeviceState!;
    return {
      ..._multiDeviceClient.command('group_step', {
        'actor': actor,
        'me': s.accountKeyId,
        'log': log,
        'action': action,
      }),
      'self': s.accountContact,
      'base': base ?? log.length,
    };
  }

  Future<Map<String, Object?>> _receivedGroupStep(
    Map<String, Object?> payload,
    String actor,
    String id,
  ) async {
    final a = multiDeviceMap(payload['action']);
    _deviceCheck(a['id'] == id);
    final db = await _ensureAndroidDbStore();
    var log = await db.deviceGroupLog(a['group'] as String);
    final base = log.length;
    if (log.isEmpty && a['kind'] == 'invite') {
      _deviceCheck((a['users'] as List).contains(_groupSelf));
      log = payload['prior'] as List;
    }
    // The device envelope is authenticated. Keep a later epoch in the
    // encrypted inbox until the control event commits, including on restart.
    final epoch = a['epoch'];
    if (a['actor'] == actor && epoch is int && epoch > log.length) {
      throw const AndroidMailboxMissingPrerequisiteException(
        'Missing earlier account group event',
      );
    }
    return _groupStep(log, actor, action: a, base: base);
  }

  Future<Map<String, Object?>> _groupAction(
    String gid,
    String kind, {
    String value = '',
    String policy = '',
    List<String> users = const [],
  }) async {
    final db = await _ensureAndroidDbStore();
    final g = await db.getGroup(gid);
    if (kind == 'message' && g?.policy == 'verified') {
      users = [
        for (final m in await db.getGroupMembers(groupId: gid))
          if (m.keyId != _groupSelf && m.isActive && m.trustState == 'verified')
            m.keyId,
      ];
    }
    return {
      'id': multiDeviceId(),
      'group': gid,
      'actor': _groupSelf,
      'kind': kind,
      'time': DateTime.now().millisecondsSinceEpoch,
      'epoch': g?.epoch ?? 0,
      'value': value,
      'policy': policy,
      'users': users,
    };
  }

  Future<AndroidMessageRecord?> _groupSend(
    String gid,
    String kind, {
    String value = '',
    String policy = '',
    List<String> users = const [],
    String text = '',
    AndroidPickedFile? file,
    AndroidGroupAudience? selection,
  }) async {
    selection?.checkSession();
    final s = _multiDeviceState!;
    final db = await _ensureAndroidDbStore();
    final me = s.accountKeyId;
    final a = await _groupAction(
      gid,
      kind,
      value: value,
      policy: policy,
      users: users,
    );
    final log = await db.deviceGroupLog(gid);
    final step = _groupStep(log, me, action: a);
    final chat = kind == 'message';
    if (chat) _deviceCheck(text.trim().isNotEmpty);
    if (selection != null) {
      _deviceCheck(
        selection.group.groupId == gid &&
            selection.group.epoch == a['epoch'] &&
            setEquals(
              selection.recipients.map((m) => m.keyId).toSet(),
              (step['targets'] as List).cast<String>().toSet(),
            ),
      );
    }
    final bytes = file == null ? null : await _deviceRead(file);
    final payload = <String, Object?>{
      'action': a,
      'prior': kind == 'invite' ? log : null,
      'text': text,
      'file': file == null ? null : _filePayload(file.name, file.mime, bytes!),
    };
    final client = _multiDeviceClient;
    final own = await client.lookup(s.accountContact);
    final selfEvent = _multiDeviceEvent(_accountGroupKind, me, payload)
      ..['logical_message_id'] = a['id'];
    final targets =
        <
          ({
            Map<String, Object?> event,
            Map<String, Object?> roster,
            Map<String, Object?> cert,
          })
        >[];
    for (final k in [...(step['targets'] as List).cast<String>(), me]) {
      final roster = k == me
          ? own
          : await client.lookup(
              multiDeviceMap(jsonDecode((await db.getContact(k))!.contactJson)),
            );
      final evt = k == me
          ? selfEvent
          : (_multiDeviceEvent(_accountGroupKind, k, payload)
              ..['logical_message_id'] = a['id']);
      final devices = roster['devices'] as List;
      _deviceCheck(devices.isNotEmpty);
      for (final cert in devices.map(multiDeviceMap)) {
        if (multiDeviceMap(cert['device_contact'])['key_id'] != s.deviceKeyId) {
          targets.add((event: evt, roster: roster, cert: cert));
        }
      }
    }
    _deviceCheck(targets.isNotEmpty);
    final first = await db.reserveMessageCounter(targets.length);
    final sealed = <Map<String, Object?>>[];
    int total = 0;
    for (final target in targets) {
      final child = client.sealDeviceChild({
        'device_identity_json': s.deviceIdentityJson,
        'sender_certificate': s.certificate,
        'sender_roster': own,
        'recipient_certificate': target.cert,
        'recipient_roster': target.roster,
        'event': target.event,
        'message_counter': androidAdvanceMessageCounter(first, sealed.length),
      });
      total += (child['envelope_b64'] as String).length;
      _deviceCheck(total <= 256 * 1024 * 1024);
      sealed.add(child);
    }
    final saved = bytes == null
        ? null
        : await _saveDeviceFile(multiDeviceMap(payload['file']), bytes);
    final id = '$me:${a['id']}';
    final message = chat
        ? AndroidMessageRecord(
            envelopeId: id,
            conversationId: gid,
            direction: 'outgoing',
            peerKeyId: me,
            peerDisplayName: s.accountContact['display_name'] as String,
            createdAtUnixMs: a['time'] as int,
            messageCounter: first,
            text: text,
            opaqueEnvelopeBase64: '',
            isRead: true,
            deliveryStatus: AndroidDeliveryStatus.pending,
            attachmentUri: saved?.uri,
            attachmentPath: saved?.displayPath,
            attachmentMime: saved?.mime,
          )
        : null;
    try {
      selection?.checkSession();
      _deviceCheck(identical(s, _multiDeviceState));
      await _stageMultiDeviceEvent(
        selfEvent,
        sealed,
        message: message,
        groupStep: step,
      );
    } catch (_) {
      if (saved != null) {
        await _secureStore.deleteSavedFile(
          uri: saved.uri,
          path: saved.displayPath,
        );
      }
      rethrow;
    }
    await _syncMultiDeviceOutgoing(justStagedLogicalId: id);
    await _refreshAndroidChatStore();
    return chat ? await db.getMessage(id) : null;
  }

  Future<_AndroidSealResult> _sealDeviceGroup(
    AndroidGroupRecord group,
    String text,
    AndroidPickedFile? file,
  ) async {
    final a = await _groupAction(group.groupId, 'message');
    _deviceCheck(group.epoch == a['epoch']);
    return _sealDevicePackage(
      AndroidContactRecord(
        keyId: group.groupId,
        displayName: group.name,
        contactJson: '{}',
      ),
      text,
      file,
      action: a,
    );
  }
}
