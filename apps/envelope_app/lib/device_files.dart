part of 'main.dart';

const _deviceUnit = 512 * 1024;
const _deviceLimit = 64 * 1024 * 1024;
const _deviceDomain = 'envelope.device-package.v1';
const _devicePackageMime = 'application/vnd.envelope.device-package.v1';
const _deviceHistoryMime = 'application/vnd.envelope.device-history.v1';

String _deviceHash(List<int> bytes) => crypto.sha256.convert(bytes).toString();
void _deviceCheck(bool valid) {
  if (!valid) throw const FormatException('账户、设备或文件校验失败。');
}

extension _DeviceFiles on _EnvelopeHomePageState {
  Future<Uint8List> _readSealSource(AndroidPickedFile file) async {
    final bytes = await _deviceRead(file);
    // The provider may have reported a stale size or changed during the
    // first pass. Check the captured bytes and EOF before reserving counters.
    var offset = 0;
    while (true) {
      final count = min(_androidOnlineFileChunkBytes, bytes.length - offset);
      final observed = await _secureStore.readPickedFileChunk(
        uri: file.uri,
        offset: offset,
        length: count == 0 ? 1 : count,
      );
      if (!listEquals(
        observed,
        Uint8List.sublistView(bytes, offset, offset + count),
      )) {
        throw const SecureStoreException('密封源文件已变化，请重新选择后重试。');
      }
      if (count == 0) return bytes;
      offset += count;
    }
  }

  Future<Uint8List> _deviceRead(
    AndroidPickedFile file, [
    int limit = _deviceLimit,
  ]) async {
    if ((file.sizeBytes ?? 0) > limit) {
      throw const SecureStoreException('文件超过大小上限。');
    }
    return _readAndroidPickedFileBytes(
      file,
      onProgress: (n, _) {
        if (n > limit) throw const SecureStoreException('文件超过大小上限。');
      },
    );
  }

  Future<AndroidSavedFile> _deviceWrite(
    String name,
    String mime,
    Uint8List bytes,
    String folder,
  ) async {
    final file = await _secureStore.createSavedFile(
      name: name,
      mime: mime,
      childDir: folder,
    );
    try {
      for (int offset = 0; offset < bytes.length; offset += _deviceUnit) {
        await _secureStore.appendSavedFileBytes(
          uri: file.uri,
          bytes: Uint8List.sublistView(
            bytes,
            offset,
            min(offset + _deviceUnit, bytes.length),
          ),
        );
      }
      return await _secureStore.finishSavedFile(
        file: file,
        bytes: bytes.length,
      );
    } catch (_) {
      await _secureStore.deleteSavedFile(uri: file.uri, path: file.displayPath);
      rethrow;
    }
  }

  Future<AndroidSavedFile> _saveDeviceFile(
    Map<String, Object?> item,
    Uint8List bytes,
  ) {
    final mime = item['mime'] as String;
    _deviceCheck(mime.length <= 256);
    return _deviceWrite(
      _safeAndroidReceivedFileName(item['name'] as String, mime),
      mime,
      bytes,
      'received',
    );
  }

  Future<Map<String, Object?>> _sendDeviceFile(
    AndroidPickedFile file,
    String? peerId,
  ) async {
    final state = _multiDeviceState!;
    final db = await _ensureAndroidDbStore();
    final contact = peerId == null ? null : await db.getContact(peerId);
    if (contact == null) throw const SecureStoreException('未知账户联系人。');
    final peer = multiDeviceMap(jsonDecode(contact.contactJson));
    final raw = await _deviceRead(file);
    final transfer = multiDeviceId();
    final name = _safeAndroidReceivedFileName(file.name, file.mime);
    final header = <String, Object?>{
      'text': '文件：$name',
      'peer_account_contact': peer,
      'transfer': transfer,
      'name': name,
      'mime': file.mime,
      'size': raw.length,
      'sha256': _deviceHash(raw),
    };
    final events = <Map<String, Object?>>[];
    final sealed = <Map<String, Object?>>[];
    final count = max(1, (raw.length + _deviceUnit - 1) ~/ _deviceUnit);
    final client = _multiDeviceClient;
    final own = await client.lookup(state.accountContact);
    final other = await client.lookup(peer);
    final targets = [
      for (final cert in other['devices'] as List)
        (cert: multiDeviceMap(cert), roster: other),
      for (final cert in own['devices'] as List)
        if (multiDeviceMap(multiDeviceMap(cert)['device_contact'])['key_id'] !=
            state.deviceKeyId)
          (cert: multiDeviceMap(cert), roster: own),
    ];
    _deviceCheck(
      (other['devices'] as List).isNotEmpty &&
          contact.keyId != state.accountKeyId,
    );
    final first = await db.reserveMessageCounter(count * targets.length);
    for (var i = 0; i < count; i++) {
      final chunk = Uint8List.sublistView(
        raw,
        i * _deviceUnit,
        min(raw.length, (i + 1) * _deviceUnit),
      );
      final event = _multiDeviceEvent('chat_file', contact.keyId, {
        ...header,
        'index': i,
        'part_hash': _deviceHash(chunk),
        'data': base64.encode(chunk),
      });
      event['logical_message_id'] = i == 0 ? transfer : '$transfer-$i';
      events.add(event);
      for (final target in targets) {
        sealed.add(
          client.sealDeviceChild({
            'device_identity_json': state.deviceIdentityJson,
            'sender_certificate': state.certificate,
            'sender_roster': own,
            'recipient_certificate': target.cert,
            'recipient_roster': target.roster,
            'event': event,
            'message_counter': androidAdvanceMessageCounter(
              first,
              sealed.length,
            ),
          }),
        );
      }
    }
    final saved = await _saveDeviceFile(header, raw);
    final message = AndroidMessageRecord(
      envelopeId: '${state.accountKeyId}:$transfer',
      conversationId: events.first['conversation_id'] as String,
      direction: 'outgoing',
      peerKeyId: contact.keyId,
      peerDisplayName: contact.displayLabel,
      createdAtUnixMs: events.first['created_at_unix_ms'] as int,
      messageCounter: 0,
      text: header['text'] as String,
      opaqueEnvelopeBase64: '',
      attachmentUri: saved.uri,
      attachmentPath: saved.displayPath,
      attachmentMime: file.mime,
      deliveryStatus: AndroidDeliveryStatus.pending,
    );
    try {
      _deviceCheck(identical(_multiDeviceState, state));
      await _stageMultiDeviceEvent(
        events.first,
        sealed,
        message: message,
        fileEvents: events,
      );
    } catch (_) {
      await _secureStore.deleteSavedFile(
        uri: saved.uri,
        path: saved.displayPath,
      );
      rethrow;
    }
    await _syncMultiDeviceOutgoing(justStagedLogicalId: message.envelopeId);
    await _refreshAndroidChatStore();
    final result = await db.getMessage(message.envelopeId) ?? message;
    return {
      'ack': {
        'status': result.deliveryStatus == AndroidDeliveryStatus.sent
            ? 'ok'
            : result.deliveryStatus,
      },
      'message': _messageToAdbJson(result),
    };
  }

  Future<Map<String, Object?>> _checkedDirectory(String id) async {
    final s = _multiDeviceState!;
    final own = id == s.accountKeyId;
    final roster = own ? s.roster : s.rosters[id];
    if (roster == null) throw const SecureStoreException('请先联网更新对方的设备名单。');
    final peer = own
        ? s.accountContact
        : multiDeviceMap(
            jsonDecode(
              (await (await _ensureAndroidDbStore()).getContact(id))!
                  .contactJson,
            ),
          );
    _multiDeviceClient.command('verify_roster', {
      'roster': roster,
      'expected_root_contact': peer,
      'min_roster_version': roster['roster_version'],
    });
    if (own) {
      _deviceCheck(
        (roster['devices'] as List).any(
          (c) => multiDeviceCanonical(c) == multiDeviceCanonical(s.certificate),
        ),
      );
    }
    return roster;
  }

  Uint8List _signedDeviceObject(String kind, Object value) {
    final s = _multiDeviceState!;
    final bytes = utf8.encode(jsonEncode(value));
    _deviceCheck(bytes.length <= 4 * _deviceLimit);
    final sig = _nativeCore.signContextPayload(
      identityJson: s.deviceIdentityJson,
      context: _deviceDomain,
      payload: '$kind:${s.accountKeyId}:${s.deviceKeyId}:${_deviceHash(bytes)}',
    );
    return utf8.encode(
      jsonEncode({
        'kind': kind,
        'account': s.accountKeyId,
        'device': s.deviceKeyId,
        'body': base64.encode(bytes),
        'signature': sig.signature,
      }),
    );
  }

  Future<
    ({Map<String, Object?> body, String owner, String device, String contact})
  >
  _checkDeviceObject(AndroidPickedFile file, String kind) async {
    final obj = multiDeviceMap(
      jsonDecode(utf8.decode(await _deviceRead(file, 6 * _deviceLimit))),
    );
    _deviceCheck(obj.length == 5 && obj['kind'] == kind);
    final owner = obj['account'] as String;
    final device = obj['device'] as String;
    await _checkedDirectory(_multiDeviceState!.accountKeyId);
    final roster = await _checkedDirectory(owner);
    final contact = jsonEncode(
      (roster['devices'] as List)
          .map(multiDeviceMap)
          .map((c) => multiDeviceMap(c['device_contact']))
          .singleWhere((c) => c['key_id'] == device),
    );
    final raw = base64.decode(obj['body'] as String);
    final sig = _nativeCore.verifyContactSignature(
      contactJson: contact,
      context: _deviceDomain,
      payload: '$kind:$owner:$device:${_deviceHash(raw)}',
      signature: obj['signature'] as String,
    );
    _deviceCheck(sig.valid && sig.keyId == device);
    return (
      owner: owner,
      device: device,
      contact: contact,
      body: multiDeviceMap(jsonDecode(utf8.decode(raw))),
    );
  }

  Map<String, Object?> _filePayload(
    String name,
    String mime,
    Uint8List bytes,
  ) => {
    'name': name,
    'mime': mime,
    'size': bytes.length,
    'sha256': _deviceHash(bytes),
    'data': base64.encode(bytes),
  };

  Future<AndroidSavedFile?> _decodeDeviceFile(Map<String, Object?> row) async {
    if (row['file'] == null) return null;
    final file = multiDeviceMap(row['file']);
    final data = base64.decode(file['data'] as String);
    _deviceCheck(
      data.length <= _deviceLimit &&
          data.length == file['size'] &&
          _deviceHash(data) == file['sha256'],
    );
    return _saveDeviceFile(file, data);
  }

  Future<_AndroidSealResult> _sealDevicePackage(
    AndroidContactRecord peer,
    String text,
    AndroidPickedFile? file, {
    Map<String, Object?>? action,
  }) async {
    final s = _multiDeviceState!;
    _deviceCheck(text.trim().isNotEmpty && peer.keyId != s.accountKeyId);
    await _checkedDirectory(s.accountKeyId);
    final db = await _ensureAndroidDbStore();
    final keys = action == null
        ? [peer.keyId]
        : (_groupStep(
                    await db.deviceGroupLog(peer.keyId),
                    s.accountKeyId,
                    action: action,
                  )['targets']
                  as List)
              .cast<String>();
    final targets = <dynamic>[];
    for (final k in keys) {
      if (!s.rosters.containsKey(k)) {
        await _multiDeviceClient.lookup(
          multiDeviceMap(jsonDecode((await db.getContact(k))!.contactJson)),
        );
      }
      targets.addAll((await _checkedDirectory(k))['devices'] as List);
    }
    final id = action?['id'] as String? ?? multiDeviceId();
    final now = DateTime.now().millisecondsSinceEpoch;
    final data = utf8.encode(
      jsonEncode({
        'id': id,
        'peer': peer.keyId,
        'action': action,
        'text': text,
        'time': now,
        'file': file == null
            ? null
            : _filePayload(file.name, file.mime, await _readSealSource(file)),
      }),
    );
    _deviceCheck(
      targets.isNotEmpty && targets.length * data.length <= 2 * _deviceLimit,
    );
    final first = await db.reserveMessageCounter(targets.length);
    final copies = <String, String>{};
    for (final item in targets) {
      final c = multiDeviceMap(multiDeviceMap(item)['device_contact']);
      final child = _nativeCore.encryptOpaqueFile(
        identityJson: s.deviceIdentityJson,
        recipientContactJson: jsonEncode(c),
        filename: 'sealed.json',
        mime: _devicePackageMime,
        payloadBytes: data,
        messageCounter: androidAdvanceMessageCounter(first, copies.length),
      );
      copies[c['key_id'] as String] = child.envelopeBase64;
    }
    final raw = _signedDeviceObject('device-seal-v1', copies);
    final saved = await _deviceWrite(
      'account-$id.envelope',
      _androidEnvelopeFileMime,
      raw,
      'sealed',
    );
    final path = _androidSavedFileDisplayPath(saved);
    final record = AndroidSealedEnvelopeRecord(
      envelopeId: id,
      kind: file == null ? 'text' : 'file',
      recipientKeyId: peer.keyId,
      recipientDisplayName: peer.displayLabel,
      createdAtUnixMs: now,
      messageCounter: first,
      sourceName: file?.name,
      payloadSize: data.length,
      envelopeSize: raw.length,
      path: path,
      uri: saved.uri,
      displayPath: saved.displayPath,
      mime: saved.mime,
      sizeBytes: raw.length,
    );
    try {
      await db.addSealedEnvelope(record);
    } catch (_) {
      await _secureStore.deleteSavedFile(
        uri: saved.uri,
        path: saved.displayPath,
      );
      rethrow;
    }
    return _AndroidSealResult(
      label: '离线密封',
      path: path,
      record: record,
      details: '已为 ${copies.length} 台设备密封。\\n$path',
    );
  }

  Future<void> _openDevicePackage(AndroidPickedFile file) async {
    final s = _multiDeviceState!;
    final obj = await _checkDeviceObject(file, 'device-seal-v1');
    final db = await _ensureAndroidDbStore();
    _deviceCheck(
      obj.owner != s.accountKeyId && obj.body.containsKey(s.deviceKeyId),
    );
    final opened = _nativeCore.decryptOpaquePayload(
      identityJson: s.deviceIdentityJson,
      senderContactJson: obj.contact,
      envelopeBase64: obj.body[s.deviceKeyId] as String,
    );
    _deviceCheck(
      opened.mime == _devicePackageMime &&
          opened.senderKeyId == obj.device &&
          opened.recipientKeyId == s.deviceKeyId,
    );
    final bytes = opened.payloadBytes;
    final row = multiDeviceMap(jsonDecode(utf8.decode(bytes)));
    _deviceCheck(
      (row['action'] != null || row['peer'] == s.accountKeyId) &&
          RegExp(r'^[0-9a-f]{32}$').hasMatch(row['id'] as String),
    );
    if (row['action'] != null) {
      final action = multiDeviceMap(row['action']);
      _deviceCheck(
        action['kind'] == 'message' && action['group'] == row['peer'],
      );
      await _receivedGroupStep(row, obj.owner, row['id'] as String);
    }
    final id = '${obj.owner}:${row['id']}';
    if (await db.getMessage(id) != null) {
      throw const FormatException('该离线信封已拆封。');
    }
    final saved = await _decodeDeviceFile(row);
    try {
      final peer = await db.getContact(obj.owner);
      final accounts = [s.accountKeyId, obj.owner]..sort();
      final m = AndroidMessageRecord(
        envelopeId: id,
        conversationId: row['action'] != null
            ? row['peer'] as String
            : 'account:${accounts.join(':')}',
        direction: 'incoming',
        peerKeyId: obj.owner,
        peerDisplayName: peer!.displayLabel,
        createdAtUnixMs: row['time'] as int,
        messageCounter: opened.messageCounter,
        text: row['text'] as String,
        opaqueEnvelopeBase64: '',
        isRead: false,
        attachmentUri: saved?.uri,
        attachmentPath: saved?.displayPath,
        attachmentMime: saved?.mime,
      );
      _deviceCheck(identical(s, _multiDeviceState));
      await db.addDeviceSeal(
        m,
        _deviceHash(bytes),
        'multi-device-counter:${s.deviceKeyId}:${obj.device}:${opened.messageCounter}',
        opened.envelopeId,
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
    await _refreshAndroidChatStore();
  }

  String _automaticHistoryPrefix(AndroidMultiDeviceState state) {
    final owner = _deviceHash(utf8.encode('${state.accountKeyId}:${state.deviceKeyId}'));
    return 'account-auto-${owner.substring(0, 24)}-';
  }

  Future<AndroidSavedFile> _exportDeviceHistory({bool automatic = false}) async {
    final s = _multiDeviceState!;
    await _checkedDirectory(s.accountKeyId);
    final db = await _ensureAndroidDbStore();
    final history = await db.deviceHistory();
    final rows = <Map<String, Object?>>[];
    int total = 0;
    for (final m in history.messages) {
      _deviceCheck(history.events.containsKey(m.envelopeId));
      Map<String, Object?>? file;
      if (m.attachmentUri?.isNotEmpty == true) {
        final name = (m.attachmentPath ?? 'file').split('/').last;
        final mime = m.attachmentMime ?? 'application/octet-stream';
        final bytes = await _deviceRead(
          AndroidPickedFile(
            name: name,
            mime: mime,
            uri: m.attachmentUri!,
            sizeBytes: null,
          ),
          _deviceLimit - total,
        );
        total += bytes.length;
        file = _filePayload(name, mime, bytes);
      }
      _deviceCheck(!m.attachmentDeleted);
      rows.add({
        'id': m.envelopeId,
        'peer': m.peerKeyId,
        'group': m.conversationId.startsWith('grp-') ? m.conversationId : null,
        'text': m.text,
        'time': m.createdAtUnixMs,
        'read': m.isRead,
        'outgoing': m.direction == 'outgoing',
        'file': file,
      });
    }
    final data = utf8.encode(
      jsonEncode({
        'version': 1,
        'owner': s.accountKeyId,
        'rows': rows,
        'events': history.events,
        'groups': history.groups,
        'contacts': [
          for (final c in history.contacts)
            {'contact': jsonDecode(c.contactJson), 'remark': c.remark},
        ],
      }),
    );
    _deviceCheck(
      identical(s, _multiDeviceState) && data.length <= 2 * _deviceLimit,
    );
    final encrypted = _nativeCore.encryptOpaqueFile(
      identityJson: s.deviceIdentityJson,
      recipientContactJson: jsonEncode(s.accountContact),
      filename: 'history.json',
      mime: _deviceHistoryMime,
      payloadBytes: data,
      messageCounter: await db.reserveMessageCounter(),
    );
    final raw = _signedDeviceObject('device-history-v1', {
      'wire': encrypted.envelopeBase64,
    });
    _deviceCheck(identical(s, _multiDeviceState));
    final prefix = automatic ? _automaticHistoryPrefix(s) : 'account-history-';
    return _deviceWrite(
      '$prefix${multiDeviceId()}.json',
      'application/json',
      raw,
      'backups',
    );
  }

  Future<void> _importDeviceHistory(
    String phrase,
    AndroidPickedFile file,
  ) async {
    final s = _multiDeviceState!;
    final root = _nativeCore.recoverIdentity(
      displayName: s.accountContact['display_name'] as String,
      recoveryPhrase: phrase,
    );
    _deviceCheck(root.keyId == s.accountKeyId);
    await _multiDeviceClient.lookup(s.accountContact);
    final obj = await _checkDeviceObject(file, 'device-history-v1');
    _deviceCheck(obj.owner == root.keyId);
    final opened = _nativeCore.decryptOpaquePayload(
      identityJson: root.identityJson,
      senderContactJson: obj.contact,
      envelopeBase64: obj.body['wire'] as String,
    );
    _deviceCheck(
      opened.mime == _deviceHistoryMime &&
          opened.senderKeyId == obj.device &&
          opened.recipientKeyId == root.keyId,
    );
    final backup = multiDeviceMap(jsonDecode(utf8.decode(opened.payloadBytes)));
    _deviceCheck(backup['version'] == 1 && backup['owner'] == s.accountKeyId);
    final contacts = <AndroidContactRecord>[];
    for (final item in (backup['contacts'] as List).map(multiDeviceMap)) {
      final c = _nativeCore.parseContact(jsonEncode(item['contact']));
      _deviceCheck(c.keyId != root.keyId);
      contacts.add(
        AndroidContactRecord(
          keyId: c.keyId,
          displayName: c.displayName,
          contactJson: c.contactJson,
          remark: item['remark'] as String?,
        ),
      );
    }
    final db = await _ensureAndroidDbStore();
    final created = <AndroidSavedFile>[];
    try {
      _deviceCheck(identical(s, _multiDeviceState));
      await db.mergeDeviceHistory(
        contacts,
        Map<String, String>.from(backup['events'] as Map),
        (backup['rows'] as List).map(multiDeviceMap).toList(),
        (row) async {
          final outgoing = row['outgoing'] as bool;
          final peer = row['peer'] as String;
          final id = row['id'] as String;
          _deviceCheck(
            (row['group'] == null
                    ? peer != root.keyId
                    : (peer == root.keyId) == outgoing) &&
                RegExp(r'^[a-f0-9]{32}$').hasMatch(peer) &&
                id.startsWith('${outgoing ? root.keyId : peer}:'),
          );
          final saved = await _decodeDeviceFile(row);
          if (saved != null) created.add(saved);
          final accounts = [peer, root.keyId]..sort();
          return AndroidMessageRecord(
            envelopeId: id,
            conversationId:
                row['group'] as String? ?? 'account:${accounts.join(':')}',
            direction: outgoing ? 'outgoing' : 'incoming',
            peerKeyId: peer,
            peerDisplayName:
                contacts
                    .where((c) => c.keyId == peer)
                    .firstOrNull
                    ?.displayLabel ??
                peer,
            createdAtUnixMs: row['time'] as int,
            messageCounter: 0,
            text: row['text'] as String,
            opaqueEnvelopeBase64: '',
            deliveryStatus: outgoing
                ? AndroidDeliveryStatus.legacySent
                : AndroidDeliveryStatus.received,
            attachmentUri: saved?.uri,
            attachmentPath: saved?.displayPath,
            attachmentMime: saved?.mime,
            isRead: outgoing || row['read'] == true,
          );
        },
        groups: [
          for (final log in (backup['groups'] as List? ?? const []))
            _groupStep(log as List, s.accountKeyId),
        ],
      );
    } catch (_) {
      for (final saved in created) {
        await _secureStore.deleteSavedFile(
          uri: saved.uri,
          path: saved.displayPath,
        );
      }
      rethrow;
    }
    await _refreshAndroidChatStore();
  }
}
