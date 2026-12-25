part of 'main.dart';

/// A lazily built child can be on the device screen but outside its list
/// (behind the composer or app bar). Count it only inside both rectangles.
@visibleForTesting
bool privateLabTileInViewport(BuildContext context) {
  if (!context.mounted ||
      WidgetsBinding.instance.lifecycleState != AppLifecycleState.resumed ||
      ModalRoute.of(context)?.isCurrent != true) {
    return false;
  }
  final box = context.findRenderObject();
  final viewport = Scrollable.maybeOf(
    context,
    axis: Axis.vertical,
  )?.context.findRenderObject();
  if (box is! RenderBox ||
      viewport is! RenderBox ||
      !box.attached ||
      !viewport.attached ||
      !box.hasSize ||
      !viewport.hasSize) {
    return false;
  }
  final screen = Offset.zero & MediaQuery.sizeOf(context);
  final clip = viewport.localToGlobal(Offset.zero) & viewport.size;
  final tile = box.localToGlobal(Offset.zero) & box.size;
  if (!tile.isFinite || !clip.isFinite) return false;
  return !screen.intersect(clip).intersect(tile).isEmpty;
}

/// A rebuild can update read or delivery flags on the same message, or
/// recycle the element for a different record in a reversed list.
@visibleForTesting
bool privateLabSameTileMessage(
  AndroidMessageRecord built,
  AndroidMessageRecord painted,
) =>
    built.envelopeId == painted.envelopeId &&
    built.conversationId == painted.conversationId &&
    built.peerKeyId == painted.peerKeyId &&
    built.direction == painted.direction &&
    built.text == painted.text;

// Explicit debug-signed build. The Android package ID and private directory are
// checked independently of the Dart build flag. No intent or network command
// channel exists. The controller must have run-as access to this package.
const _privateLabEnabled =
    !kReleaseMode && bool.fromEnvironment('ENVELOPE_PRIVATE_LAB');

@visibleForTesting
String privateLabPackage({
  bool second = const bool.fromEnvironment('ENVELOPE_SECOND_LAB'),
  bool third = const bool.fromEnvironment('ENVELOPE_THIRD_LAB'),
  bool fourth = const bool.fromEnvironment('ENVELOPE_FOURTH_LAB'),
  bool fifth = const bool.fromEnvironment('ENVELOPE_FIFTH_LAB'),
  bool sixth = const bool.fromEnvironment('ENVELOPE_SIXTH_LAB'),
  bool seventh = const bool.fromEnvironment('ENVELOPE_SEVENTH_LAB'),
  bool eighth = const bool.fromEnvironment('ENVELOPE_EIGHTH_LAB'),
  bool ninth = const bool.fromEnvironment('ENVELOPE_NINTH_LAB'),
}) {
  final selected = [
    if (second) 'com.iamlouis.envelope.lab2',
    if (third) 'com.iamlouis.envelope.lab3',
    if (fourth) 'com.iamlouis.envelope.lab4',
    if (fifth) 'com.iamlouis.envelope.lab5',
    if (sixth) 'com.iamlouis.envelope.lab6',
    if (seventh) 'com.iamlouis.envelope.lab7',
    if (eighth) 'com.iamlouis.envelope.lab8',
    if (ninth) 'com.iamlouis.envelope.lab9',
  ];
  if (selected.length > 1) {
    throw StateError('Conflicting private lab package selectors');
  }
  return selected.isEmpty ? 'com.iamlouis.envelope.lab' : selected.single;
}

// Private loopback only. Ports 38445/38446 belong to the N3 transport.
final _labOrigins = Set<String>.unmodifiable({
  'https://127.0.0.1:38443/',
  'https://127.0.0.1:38444/',
  for (var port = 38447; port <= 38546; port++) 'https://127.0.0.1:$port/',
});

// Created by main's private HTTP override before runApp. A rebuilt page
// keeps the process clock. A new process must be calibrated separately.
@visibleForTesting
final class PrivateLabClock {
  PrivateLabClock._();

  static final process = PrivateLabClock._();
  final _elapsed = Stopwatch()..start();
  final _session = multiDeviceId();

  Map<String, Object?> probe() => {
    'mono_session': _session,
    'mono_ms': _elapsed.elapsedMilliseconds,
  };

  // Sample both clocks at the callback itself. Never derive a monotonic
  // value from a wall time, relay adjustment or later JSONL write.
  Map<String, Object?> stamp(String phase) {
    final wall = DateTime.now().millisecondsSinceEpoch;
    final mono = _elapsed.elapsedMilliseconds;
    return {
      'mono_session': _session,
      '${phase}_ms': wall,
      '${phase}_mono_ms': mono,
    };
  }
}

class _PrivateLabHttp extends HttpOverrides {
  final clock = PrivateLabClock.process;
  String? pin;
  String? lanHost;
  String lastTls = 'not_attempted';

  @override
  HttpClient createHttpClient(SecurityContext? context) {
    final isolated = SecurityContext(withTrustedRoots: false);
    final client = super.createHttpClient(isolated);
    client.findProxy = (_) => 'DIRECT';
    client.connectionFactory = (uri, proxyHost, proxyPort) {
      if (pin == null ||
          uri.scheme != 'https' ||
          uri.host != '127.0.0.1' ||
          !_labOrigins.contains('${uri.origin}/') ||
          proxyHost != null) {
        lastTls = 'origin_denied';
        throw const SocketException('Private lab origin denied');
      }
      // A custom HttpClient connectionFactory owns TLS, including validation.
      // With no system roots, only the exact ephemeral certificate can pass.
      final expected = pin;
      lastTls = 'connecting';
      return SecureSocket.startConnect(
        lanHost ?? uri.host,
        uri.port,
        context: isolated,
        onBadCertificate: (cert) {
          final verified =
              crypto.sha256.convert(cert.der).toString() == expected;
          lastTls = verified ? 'pinned' : 'pin_mismatch';
          return verified;
        },
      );
    };
    return client;
  }
}

class _PrivateLab {
  _PrivateLab(this.page);
  final _EnvelopeHomePageState page;
  late final Directory _dir;
  Timer? _timer;
  bool _handling = false;
  Map<String, Object?>? bootstrap;
  String get url => bootstrap == null
      ? ''
      : (bootstrap!['bootstrap_urls'] as List).first as String;
  int get _now => DateTime.now().millisecondsSinceEpoch;
  PrivateLabClock get _clock =>
      (HttpOverrides.current as _PrivateLabHttp).clock;
  int relayNow() => _now + (bootstrap?['clock_offset_ms'] as int? ?? 0);
  File _file(String name) => File(p.join(_dir.path, name));
  Map<String, Object?>? _sending;
  final _inbox = <String, Map<String, Object?>>{};
  final _logicalByEnvelope = <String, String>{};

  Future<void> start() async {
    if (!_privateLabEnabled || !Platform.isAndroid) return;
    final package = privateLabPackage();
    final logs = Directory(await page._secureStore.getDiagnosticLogDirectory());
    final files = logs.parent;
    if (p.basename(files.path) != 'files' ||
        p.basename(files.parent.path) != package) {
      throw StateError('Refused private lab in another package');
    }
    _dir = await Directory(p.join(files.path, 'lab')).create(recursive: true);
    final saved = _file('bootstrap.json');
    if (await saved.exists()) {
      _setBootstrap(multiDeviceMap(jsonDecode(await saved.readAsString())));
    }
    if (!page.mounted) return;
    page._androidHomeTab = _AndroidHomeTab.chat;
    _timer = Timer.periodic(const Duration(milliseconds: 70), (_) {
      if (!_handling && page.mounted) unawaited(_poll());
    });
  }

  void stop() => _timer?.cancel();

  void _setBootstrap(Map<String, Object?> input) {
    final endpoints = (input['bootstrap_urls'] as List).cast<String>();
    final pin = (input['tls_der_sha256'] as String).toLowerCase();
    final lan = input['lan_host'];
    final offset = input['clock_offset_ms'] ?? 0;
    if (endpoints.isEmpty ||
        offset is! int ||
        offset < -30000 ||
        offset > 30000 ||
        endpoints.toSet().length != endpoints.length ||
        !endpoints.every(_labOrigins.contains) ||
        (lan != null && lan != '192.168.20.43' && lan != '192.168.30.26') ||
        !RegExp(r'^[0-9a-f]{64}$').hasMatch(pin) ||
        input['cluster_id'] is! String ||
        input['admin_public'] is! String) {
      throw const FormatException('Invalid lab origins or pin');
    }
    if (bootstrap != null &&
        (bootstrap!['cluster_id'] != input['cluster_id'] ||
            bootstrap!['admin_public'] != input['admin_public'] ||
            bootstrap!['tls_der_sha256'] != pin)) {
      throw StateError('Lab trust inputs differ');
    }
    (HttpOverrides.current as _PrivateLabHttp)
      ..pin = pin
      ..lanHost = lan as String?;
    bootstrap = {
      'admin_public': input['admin_public'],
      'cluster_id': input['cluster_id'],
      'bootstrap_urls': endpoints,
      'tls_der_sha256': pin,
      'lan_host': ?lan,
      'clock_offset_ms': offset,
    };
  }

  String? _errorClass(Object? error) {
    if (error == null) return null;
    final detail = error.toString().toLowerCase();
    for (final flag in [
      'expired',
      'certificate_verify_failed',
      'handshake',
      'invalid signature',
      'connection unavailable',
      'connection refused',
      'timed out',
      'no authenticated ready leader',
      'cannot verify cluster configuration',
      'rollback',
      'auth_failed',
      'no_quorum',
      'not_leader',
      'rate_limited',
      'databaseexception',
      'formatexception',
    ]) {
      if (detail.contains(flag)) return flag;
    }
    return 'other';
  }

  void _write(String name, Map<String, Object?> data) {
    final tmp = _file('$name.tmp');
    tmp.writeAsStringSync(jsonEncode(data), flush: true);
    tmp.renameSync(_file(name).path);
  }

  Future<void> _poll() async {
    _handling = true;
    String? id;
    try {
      final source = _file('cmd.json');
      if (!await source.exists()) return;
      final cmd = await source.rename(_file('processing.json').path);
      late final Map<String, Object?> args;
      try {
        if (await cmd.length() > 512 * 1024) throw const FormatException();
        args = multiDeviceMap(jsonDecode(await cmd.readAsString()));
      } finally {
        await cmd.delete();
      }
      final key = args['id'] as String;
      if (!RegExp(r'^[a-zA-Z0-9_-]{1,64}$').hasMatch(key) ||
          const {'cmd', 'bootstrap', 'processing'}.contains(key)) {
        return;
      }
      if (await _file('$key.json').exists()) return;
      id = key;
      final result = switch (args['op']) {
        'load' => await _load(args),
        'send' => await _send(args),
        'ping' => <String, Object?>{},
        'clock' => _clock.probe(),
        _ => throw const FormatException(),
      };
      _write('$id.json', {
        ...result,
        'id': id,
        'ok': true,
        'now_ms': _now,
        'active':
            WidgetsBinding.instance.lifecycleState == AppLifecycleState.resumed,
        'transport_host': bootstrap?['lan_host'] ?? '127.0.0.1',
        'clock_offset_ms': bootstrap?['clock_offset_ms'] ?? 0,
        'tls': (HttpOverrides.current as _PrivateLabHttp).lastTls,
        'sync_error_class': _errorClass(page._androidLastMessageSyncError),
        'last_sync_ms': page._androidLastMessageSyncAt?.millisecondsSinceEpoch,
        'sync_error': page._androidLastMessageSyncError != null,
        'chat_open': page._androidHomeTab == _AndroidHomeTab.chat,
        'chat_rows': page._androidMessagesForSelectedConversation().length,
        'awaiting_visible': _inbox.values
            .where((r) => r['visible_ms'] == null)
            .length,
        'awaiting_ack': _inbox.values.where((r) => r['ack_ms'] == null).length,
        'device_key_id': page._multiDeviceState?.deviceKeyId,
      });
    } catch (error) {
      // Never log the command, identity, private key or raw exception.
      if (id != null) {
        _write('$id.json', {
          'id': id,
          'ok': false,
          'now_ms': _now,
          'error': error is RelayHaException
              ? error.code
              : error.runtimeType.toString(),
          'step': _step,
          'detail_class': _errorClass(error),
          'tls': (HttpOverrides.current as _PrivateLabHttp).lastTls,
        });
      }
    } finally {
      _handling = false;
    }
  }

  String _step = 'init';
  Future<Map<String, Object?>> _load(Map<String, Object?> args) async {
    _step = 'fixture';
    final fixture = multiDeviceMap(args['fixture']);
    final trust = multiDeviceMap(args['bootstrap']);
    for (final key in ['cluster_id', 'admin_public']) {
      if (fixture[key] != trust[key]) throw const FormatException();
    }
    final identity = jsonEncode(fixture['device_identity']);
    final cert = multiDeviceMap(fixture['certificate']);
    final contact = multiDeviceMap(fixture['root_contact']);
    final roster = multiDeviceMap(fixture['roster']);
    final peer = multiDeviceMap(fixture['peer_contact']);
    final peerRoster = multiDeviceMap(fixture['peer_roster']);
    final native = page._nativeCore;
    _step = 'verify_device';
    final device = native.parseContact(
      native.contactFromIdentityJson(identity),
    );
    if (device.keyId != multiDeviceMap(cert['device_contact'])['key_id'] ||
        !(roster['devices'] as List).any(
          (item) => multiDeviceCanonical(item) == multiDeviceCanonical(cert),
        ) ||
        contact['key_id'] == peer['key_id']) {
      throw const FormatException();
    }
    final prior = await page._secureStore.readIdentity();
    if (prior != null && prior.keyId != device.keyId) {
      throw StateError('Different lab device');
    }
    _step = 'verify_rosters';
    for (final pair in [(contact, roster), (peer, peerRoster)]) {
      native.multiDevice({
        'op': 'verify_roster',
        'now_unix_ms': _now,
        'roster': pair.$2,
        'expected_root_contact': pair.$1,
        'min_roster_version': 1,
      });
    }
    _step = 'trust';
    page._stopAndroidMailboxAutoPull();
    try {
      await page._androidRelaySync?.future;
      _setBootstrap(trust);
      final oldClient = page._androidRelayClient;
      page._androidRelayClient = null;
      if (oldClient != null) {
        try {
          (await oldClient).close();
        } catch (_) {
          // A failed connection created no usable HTTP client.
        }
      }
      _write('bootstrap.json', bootstrap!);
      _step = 'store_device';
      if (await page._secureStore.readMultiDeviceState() == null) {
        final state = AndroidMultiDeviceState(
          deviceIdentityJson: identity,
          pairingRequest: {
            'device_contact': cert['device_contact'],
            'device_id': cert['device_id'],
          },
          certificate: cert,
          roster: roster,
          rosters: {
            contact['key_id'] as String: roster,
            peer['key_id'] as String: peerRoster,
          },
          publishedVersion: '1',
          publishedRosterVersion: (roster['roster_version'] as num).toInt(),
        );
        await page._secureStore.writeMultiDeviceState(state.toJson());
        await page._secureStore.writeIdentity(identity);
      }
      await page._refreshSecureIdentity(startP2p: false);
      if (page._secureIdentity?.keyId != device.keyId ||
          page._multiDeviceState?.deviceKeyId != device.keyId) {
        throw StateError('Missing lab identity');
      }
      _step = 'store_contact';
      final parsed = native.parseContact(jsonEncode(peer));
      final record = AndroidContactRecord(
        keyId: parsed.keyId,
        displayName: parsed.displayName,
        contactJson: parsed.contactJson,
      );
      await (await page._ensureAndroidDbStore()).upsertContact(record);
      page._openAndroidChat(record);
      await page._refreshAndroidChatStore();
      _step = 'relay_discovery';
      final relay = await page._getAndroidRelayClient();
      final status = await relay.discover();
      return {
        'peer_key_id': parsed.keyId,
        'account_key_id': contact['key_id'],
        'node_id': status['node_id'],
      };
    } finally {
      if (page.mounted) page._startAndroidMailboxAutoPull();
    }
  }

  Future<Map<String, Object?>> _send(Map<String, Object?> args) async {
    _step = 'send_input';
    final text = args['text'] as String;
    if (!text.startsWith('LAB') ||
        text.length > 65536 ||
        text.trim() != text ||
        args['recipient_key_id'] == null ||
        args['recipient_key_id'] != page._selectedAndroidContactKeyId ||
        page._busy ||
        page._multiDeviceState?.isBound != true ||
        WidgetsBinding.instance.lifecycleState != AppLifecycleState.resumed) {
      throw const FormatException();
    }
    page._androidMessageController.text = text;
    await WidgetsBinding.instance.endOfFrame.timeout(
      const Duration(seconds: 3),
    );
    _step = 'send';
    final event = _sending = {
      'type': 'send',
      'text': text,
      ..._clock.stamp('click'),
    };
    try {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (page.mounted &&
            (page._busy || page._androidMessageController.text.isEmpty)) {
          event.addAll(_clock.stamp('feedback'));
        }
      });
      await page._sendAndroidMessageFromUi();
      if (event['queued_ms'] == null) throw StateError('Not staged');
      _emit(event);
      return event;
    } finally {
      _sending = null;
    }
  }

  void sendPhase(String key) {
    _sending?[key] = _now;
  }

  final _receivePhases = <String, int>{};
  AndroidWakeTiming? _wake;

  void mailboxWake(AndroidWakeTiming? wake) => _wake = wake;

  void receivePhase(String key) {
    if (key == 'sync_begin_ms') {
      _receivePhases.clear();
      final wake = _wake;
      _wake = null;
      if (wake != null) {
        _receivePhases.addAll({
          'wake_changed': wake.changed ? 1 : 0,
          'wake_initial': wake.initial ? 1 : 0,
          'wake_early': wake.early ? 1 : 0,
          'wake_wait_ms': wake.waitMs,
          'wake_timer_ms': wake.timerMs,
          'wake_gated_ms': wake.gatedMs,
        });
      }
    }
    if (key == 'open_begin_ms') {
      _receivePhases.remove('directory_preload_age_us');
      _receivePhases.remove('directory_preload_used');
      _receivePhases.remove('directory_ready_ms');
    }
    if (key == 'sql_begin_ms') {
      _receivePhases.remove('sql_business_ready_ms');
      _receivePhases.remove('sql_combined_begin_ms');
    }
    _receivePhases[key] = _now;
  }

  void directoryRead() => receivePhase('directory_ready_ms');

  void inboxOverlap(int? ageUs, bool used) {
    if (ageUs != null) _receivePhases['directory_preload_age_us'] = ageUs;
    _receivePhases['directory_preload_used'] = used ? 1 : 0;
  }

  void identityTiming(String key, int microseconds) {
    _receivePhases[key] = microseconds;
  }

  void pullTiming(String key, int value) {
    _receivePhases[key] = (_receivePhases[key] ?? 0) + value;
  }

  void pullPage(int requestMs, int verifyMs, int persistMs) {
    for (final entry in {
      'pull_request_ms': requestMs,
      'pull_verify_ms': verifyMs,
      'pull_persist_ms': persistMs,
    }.entries) {
      pullTiming(entry.key, entry.value);
    }
  }

  void queued(
    String text,
    Map<String, Object?> message,
    List<Map<String, Object?>> sealed,
  ) {
    final event = _sending;
    if (event == null || event['text'] != text) return;
    event.addAll({
      'logical_message_id': message['logical_message_id'],
      ..._clock.stamp('queued'),
      'envelope_ids': {
        for (final row in sealed)
          row['recipient_key_id'] as String: row['envelope_id'],
      },
    });
  }

  void _emit(Map<String, Object?> event, {bool readControl = false}) {
    try {
      _file(readControl ? 'read-sync.jsonl' : 'events.jsonl')
          .writeAsStringSync('${jsonEncode(event)}\n', mode: FileMode.append);
    } on FileSystemException {
      // Missing evidence fails the test. A diagnostic cannot undo a real commit.
    }
  }

  void stored(AndroidMessageRecord message, Map<String, Object?> opened) {
    if (!message.text.startsWith('LAB')) return;
    final storedAt = _clock.stamp('stored');
    final envelope = opened['envelope_id'] as String;
    final id = message.envelopeId;
    _logicalByEnvelope[envelope] = id;
    final row = _inbox[id] = {
      'type': 'receive',
      'text': message.text,
      'logical_message_id': multiDeviceMap(
        opened['event'],
      )['logical_message_id'],
      'envelope_id': envelope,
      'direction': message.direction,
      ...storedAt,
    };
    final elapsed = Stopwatch()..start();
    _emit({...row, 'type': 'stored', ..._receivePhases});
    _receivePhases['prior_stored_write_us'] = elapsed.elapsedMicroseconds;
  }

  final _uiSource = PrivateLabUiSource();

  void observeUiSource(
    BuildContext context,
    String peer,
    List<AndroidMessageRecord> messages,
  ) {
    if (_inbox.isEmpty) return;
    final view = page._visibleAndroidInboxView();
    final state = page._multiDeviceState;
    if (view == null ||
        view.peer != peer ||
        state == null ||
        !state.isBound ||
        state.deviceKeyId != page._secureIdentity?.keyId) {
      return;
    }
    final route = ModalRoute.of(context);
    _uiSource.observe(
      active: () =>
          context.mounted &&
          route?.isCurrent == true &&
          identical(page._multiDeviceState, state) &&
          page._visibleAndroidInboxView() == view,
      clock: _clock,
      account: state.accountKeyId,
      peer: peer,
      messages: messages,
      stored: _inbox,
      append: (lines) =>
          _file('ui_source.jsonl')
              .writeAsStringSync(lines, mode: FileMode.append),
    );
  }

  void observeTile(BuildContext context, AndroidMessageRecord message) {
    final row = _inbox[message.envelopeId];
    if (row == null || row['visible_ms'] != null) return;
    final view = page._visibleAndroidInboxView();
    final state = page._multiDeviceState;
    if (view == null ||
        view.peer != message.peerKeyId ||
        state == null ||
        !state.isBound ||
        state.deviceKeyId != page._secureIdentity?.keyId) {
      return;
    }
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!context.mounted ||
          row['visible_ms'] != null ||
          !identical(_inbox[message.envelopeId], row) ||
          !identical(page._multiDeviceState, state) ||
          page._visibleAndroidInboxView() != view ||
          !privateLabTileInViewport(context)) {
        return;
      }
      // The element may have been reused for a new row between build and paint.
      final tile = context.widget;
      if (tile is! _AndroidMessageTile ||
          !privateLabSameTileMessage(message, tile.message) ||
          tile.message.direction != row['direction'] ||
          tile.message.text != row['text']) {
        return;
      }
      row.addAll(_clock.stamp('visible'));
      _emit({...row, 'type': 'visible'});
      _finish(message.envelopeId, row);
    });
  }

  void acknowledged(String envelopeId) {
    final id = _logicalByEnvelope[envelopeId];
    final row = _inbox[id];
    if (id == null || row == null) return;
    row.addAll(_clock.stamp('ack'));
    _emit({...row, 'type': 'ack'});
    _finish(id, row);
  }

  void _finish(String id, Map<String, Object?> row) {
    if (row['ack_ms'] == null || row['visible_ms'] == null) return;
    _emit(row);
    _logicalByEnvelope.remove(row['envelope_id']);
    _inbox.remove(id);
  }
}
