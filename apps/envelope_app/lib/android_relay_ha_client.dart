import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'android_relay_ha_store.dart';
import 'relay_ha_json.dart';

typedef RelayHaNative = Map<String, Object?> Function(
  Map<String, Object?> input,
);
typedef RelayHaTiming = void Function(String key, int value);
typedef RelayHaTransport = Future<Map<String, Object?>> Function(
  Uri endpoint,
  String method,
  String path,
  Map<String, Object?>? body,
);

enum RelayConnectionState {
  discovering,
  readyNormal,
  readyDegraded,
  suspect,
  noQuorum,
  recovering,
  upgradeRequired,
}

class RelayHaException implements Exception {
  const RelayHaException(
    this.code, {
    this.retryAfter,
    this.detail = '',
    this.reasonCode,
  });
  final String code;
  final Duration? retryAfter;
  final String detail;
  final String? reasonCode;
  bool get permitsFailover => const {
    'NOT_LEADER',
    'NOT_READY',
    'NO_QUORUM',
    'REPLICA_UNAVAILABLE',
    'PAYLOAD_UNAVAILABLE',
    'TRANSPORT_ERROR',
  }.contains(code);
  @override
  String toString() => '$code${detail.isEmpty ? '' : ': $detail'}';
}

// Only a deadline from the supplemental GET can produce this marker.
// A failure in signature verification or durable storage is never a GET timeout.
class _StatusProbeTimeout extends RelayHaException {
  const _StatusProbeTimeout() : super('TRANSPORT_ERROR', detail: 'Timed out');
}

/// A v2-only transport: static trust, dynamic leadership and business endpoint
/// are separate. Clients authenticate a leader; they never elect one.
class AndroidRelayHaClient {
  AndroidRelayHaClient({
    required this.adminPublic,
    required this.clusterId,
    required List<String> bootstrapUrls,
    required this.native,
    required this.store,
    RelayHaTransport? transport,
    int Function()? now,
  }) : bootstrapUris = bootstrapUrls.map(Uri.parse).toList(growable: false),
       _transportOverride = transport,
       _now = now ?? (() => DateTime.now().millisecondsSinceEpoch) {
    if (bootstrapUris.isEmpty ||
        bootstrapUris.any(
          (uri) =>
              uri.scheme != 'https' ||
              uri.host.isEmpty ||
              uri.userInfo.isNotEmpty ||
              uri.hasQuery ||
              uri.hasFragment ||
              uri.path != '/',
        )) {
      throw const FormatException(
        'HA bootstrap requires HTTPS origin URLs ending in /',
      );
    }
    _http.connectionTimeout = const Duration(seconds: 3);
  }

  final String adminPublic;
  final String clusterId;
  final List<Uri> bootstrapUris;
  final RelayHaNative native;
  final AndroidRelayHaStore store;
  final RelayHaTransport? _transportOverride;
  final int Function() _now;
  final HttpClient _http = HttpClient();
  static final _mailboxRevision = RegExp(r'^[0-9a-fA-F]{64}$');
  HttpClient? _waitHttp;
  Future<Map<String, Object?>>? _discovery;
  Map<String, Object?>? _config;
  Map<String, Object?>? _watermark;
  Map<String, Object?>? _leaderStatus;
  Stopwatch? _readyAge;
  Uri? _active;
  Uri? _nextDiscoveryOrigin;
  RelayConnectionState state = RelayConnectionState.discovering;
  Uri? get activeBaseUri => _active;
  Map<String, Object?>? get config =>
      _config == null ? null : Map.unmodifiable(_config!);

  void close() {
    cancelMailboxWait();
    _http.close(force: true);
  }

  void cancelMailboxWait() {
    _waitHttp?.close(force: true);
    _waitHttp = null;
  }

  Future<Map<String, Object?>> discover({
    bool force = false,
    RelayHaTiming? onTiming,
  }) async {
    final pending = _discovery;
    if (pending != null) return pending;
    final status = _leaderStatus;
    if (!force &&
        status != null &&
        _active != null &&
        _config != null &&
        BigInt.parse(_config!['not_after'] as String) > BigInt.from(_now()) &&
        BigInt.parse(status['expires_at'] as String) > BigInt.from(_now())) {
      return status;
    }
    final next = _discover(onTiming);
    _discovery = next;
    try {
      return await next;
    } finally {
      if (identical(_discovery, next)) _discovery = null;
    }
  }

  Future<Map<String, Object?>> _discover(RelayHaTiming? onTiming) async {
    final budget = Stopwatch();
    Future<void> backoff(int ms) async {
      if (ms <= 0) return;
      onTiming?.call('pull_backoff_ms', ms);
      await Future<void>.delayed(Duration(milliseconds: ms));
    }

    try {
      onTiming?.call('pull_discovery_runs', 1);
      return await _discoverOnce(
        beforeProbe: () async {
          budget.start();
          await backoff(40);
          // Spend at most 100 ms of the existing 500 ms fallback on the
          // wait and one status GET. Timer jitter cannot extend the GET cap.
          const cap = Duration(milliseconds: 60);
          final left = const Duration(milliseconds: 100) - budget.elapsed;
          return left > cap ? cap : left;
        },
        onTiming: onTiming,
      );
    } on RelayHaException catch (error) {
      if (error.reasonCode != 'NO_READY_LEADER') rethrow;
      await backoff(500 - budget.elapsedMilliseconds);
      onTiming?.call('pull_discovery_runs', 1);
      return _discoverOnce();
    }
  }

  // Only a known leader's single outstanding commit can qualify. All new
  // observations have already passed the native challenge, signature, clock
  // and rollback checks and their watermarks are durable. The former lease
  // identifies the node to ask, never authorizes a business request.
  bool _justBehind(
    Map<String, Object?> previous,
    List<Map<String, Object?>> observations,
  ) {
    if (observations.length < 2 ||
        previous['reason_code'] != 'OK' ||
        previous['leader_node_id'] != previous['node_id'] ||
        previous['leader_term'] == null ||
        previous['leader_term'] == '0') {
      return false;
    }
    final leader = observations.first;
    final now = BigInt.from(_now());
    if (BigInt.parse(previous['expires_at'] as String) + BigInt.from(5000) <= now ||
        leader['role'] != 'leader' ||
        leader['node_id'] != previous['node_id'] ||
        observations.skip(1).any((peer) =>
            peer['role'] != 'follower' && peer['role'] != 'recovering') ||
        observations.any((status) =>
            status['reason_code'] != 'OK' ||
            status['ready'] != false ||
            status['mode'] != 'unavailable' ||
            status['leader_node_id'] != previous['node_id'] ||
            status['leader_term'] != previous['leader_term'] ||
            BigInt.parse(status['expires_at'] as String) <= now)) {
      return false;
    }
    final applied = BigInt.tryParse(leader['applied_index'] as String? ?? '');
    final head = BigInt.tryParse(leader['commit_index'] as String? ?? '');
    final prior = BigInt.tryParse(previous['commit_index'] as String? ?? '');
    return applied != null &&
        prior != null &&
        applied >= prior &&
        head == applied + BigInt.one;
  }

  Future<Map<String, Object?>> _discoverOnce({
    Future<Duration> Function()? beforeProbe,
    RelayHaTiming? onTiming,
  }) async {
    final wasNormal = state == RelayConnectionState.readyNormal;
    state = RelayConnectionState.discovering;
    final prior = _leaderStatus;
    final priorAge = _readyAge;
    final priorConfig = _config;
    _leaderStatus = null;
    _readyAge = null;
    final previousActive = _active;
    _active = null;
    var clean = true;
    void markRetry() => clean = false;
    await _loadConfig(previousActive, markRetry);
    final config = _config!;
    final nodes = (config['business_nodes'] as List)
        .map((node) => (node as Map).cast<String, Object?>())
        .toList();
    final preferred = nodes.indexWhere((node) => _endpoint(node) == previousActive);
    if (preferred > 0) nodes.insert(0, nodes.removeAt(preferred));
    var noQuorum = false;
    Object? lastError;
    final observations = <Map<String, Object?>>[];
    for (var i = 0; i <= nodes.length; i++) {
      final probing = i == nodes.length;
      Duration? probeBudget;
      if (probing) {
        if (beforeProbe == null ||
            !wasNormal ||
            !clean ||
            noQuorum ||
            lastError != null ||
            prior == null ||
            priorAge == null ||
            priorAge.elapsed > const Duration(seconds: 10) ||
            observations.length != nodes.length ||
            _endpoint(nodes.first) != previousActive ||
            jsonEncode(priorConfig) != jsonEncode(config) ||
            !_justBehind(prior, observations)) {
          break;
        }
        probeBudget = await beforeProbe();
        if (probeBudget <= Duration.zero ||
            priorAge.elapsed > const Duration(seconds: 10) ||
            !_justBehind(prior, observations)) {
          break;
        }
        onTiming?.call('pull_lag_probes', 1);
      }
      final node = probing ? nodes.first : nodes[i];
      final endpoint = _endpoint(node);
      final nonce = _nonce();
      final timer = probing && onTiming != null ? (Stopwatch()..start()) : null;
      int? getMs;
      var failureMetric = 'pull_lag_get_failed';
      try {
        final path =
            'v2/cluster/status?nonce=${Uri.encodeQueryComponent(nonce)}';
        // Only the supplemental status GET is bounded by probeBudget. Never
        // time out a verified watermark write or retry the probe on busy.
        final response = probing
            ? await _requestOnce(
                endpoint,
                'GET',
                path,
                null,
                statusProbe: probeBudget,
              )
            : await _request(endpoint, 'GET', path, null, onRetry: markRetry);
        getMs = timer?.elapsedMilliseconds;
        failureMetric = 'pull_lag_verify_failed';
        Map<String, Object?> verifyStatus() => native({
          'op': 'verify_status',
          'config': config,
          'status': response,
          'nonce': nonce,
          'now': _now().toString(),
          'watermark': _watermark,
        });
        late final Map<String, Object?> verified;
        try {
          verified = verifyStatus();
        } on Exception {
          // Only defer a second verification. Do not advance the local clock,
          // relax the validity window, or commit any unverified status.
          final issued = int.tryParse('${response['issued_at']}');
          final now = _now();
          if (issued == null || issued <= now || issued > now + 3000) rethrow;
          await Future<void>.delayed(
            Duration(milliseconds: max(25, issued - now - 950)),
          );
          verified = verifyStatus();
        }
        final status = (verified['status'] as Map).cast<String, Object?>();
        if (status['node_id'] != node['node_id']) {
          throw const FormatException(
            'Status signer does not match requested endpoint',
          );
        }
        final watermark = (verified['watermark'] as Map)
            .cast<String, Object?>();
        failureMetric = 'pull_lag_save_failed';
        await store.saveClusterState({
          'config': config,
          'watermark': watermark,
          'active_base_uri': status['role'] == 'leader'
              ? endpoint.toString()
              : null,
        });
        _watermark = watermark;
        failureMetric = 'pull_lag_verify_failed';
        observations.add(status);
        if (status['role'] == 'leader' &&
            status['ready'] == true &&
            (status['mode'] == 'normal' || status['mode'] == 'degraded')) {
          if (probing &&
              (status['mode'] != 'normal' ||
                  status['reason_code'] != 'OK' ||
                  status['leader_term'] != prior!['leader_term'] ||
                  status['leader_node_id'] != prior['node_id'] ||
                  BigInt.parse(status['expires_at'] as String) <= BigInt.from(_now()) ||
                  BigInt.parse(status['applied_index'] as String) <
                      BigInt.parse(observations.first['commit_index'] as String))) {
            onTiming?.call('pull_lag_rejected', 1);
            break;
          }
          _active = endpoint;
          _nextDiscoveryOrigin = null;
          _leaderStatus = status;
          _readyAge = Stopwatch()..start();
          if (probing) onTiming?.call('pull_lag_ready', 1);
          state = status['mode'] == 'normal'
              ? RelayConnectionState.readyNormal
              : RelayConnectionState.readyDegraded;
          return status;
        }
        if (probing) onTiming?.call('pull_lag_not_ready', 1);
        noQuorum |= status['reason_code'] == 'NO_QUORUM';
      } catch (error) {
        if (error is RelayHaException && error.code == 'UPGRADE_REQUIRED') {
          state = RelayConnectionState.upgradeRequired;
          rethrow;
        }
        if (probing) {
          onTiming?.call('pull_lag_failed', 1);
          onTiming?.call(
            error is _StatusProbeTimeout ? 'pull_lag_timeout' : failureMetric,
            1,
          );
          // A failed speculative read grants no authority. Fall back to
          // the original full pass, unless the server demands a stop.
          if (error is! RelayHaException ||
              (error.code != 'RATE_LIMITED' && error.code != 'NO_QUORUM')) {
            break;
          }
        }
        noQuorum |= error is RelayHaException && error.code == 'NO_QUORUM';
        lastError = error;
      } finally {
        if (timer != null) {
          final elapsed = timer.elapsedMilliseconds;
          onTiming?.call('pull_lag_get_ms', getMs ?? elapsed);
          onTiming?.call('pull_lag_probe_ms', elapsed);
        }
      }
    }
    state = noQuorum
        ? RelayConnectionState.noQuorum
        : RelayConnectionState.recovering;
    if (lastError is RelayHaException && lastError.code == 'RATE_LIMITED') {
      state = RelayConnectionState.suspect;
      throw lastError;
    }
    throw RelayHaException(
      noQuorum ? 'NO_QUORUM' : 'NOT_READY',
      reasonCode: lastError == null && !noQuorum ? 'NO_READY_LEADER' : null,
      detail: lastError?.toString() ?? 'No authenticated ready leader',
    );
  }

  static Uri _endpoint(Map node) {
    final uri = Uri.parse(node['public_url'] as String);
    return uri.path.isEmpty ? uri.replace(path: '/') : uri;
  }

  Future<void> _loadConfig(Uri? previousActive, void Function() markRetry) async {
    // Only a freshly verified cache may extend the discovery origins after
    // restarting. The watermark remains authoritative even if the cache expires.
    var cached = _config;
    if (cached == null) {
      final state = await store.clusterState(clusterId);
      if (state?['config'] is Map && state?['watermark'] is Map) {
        try {
          final signed = native({
            'op': 'verify_config',
            'config': state!['config'],
            'admin_public': adminPublic,
            'now': _now().toString(),
          });
          final floor = state['watermark'] as Map;
          if (signed['cluster_id'] == clusterId &&
              floor['cluster_id'] == clusterId &&
              signed['control_generation'] == floor['control_generation'] &&
              signed['config_epoch'] == floor['config_epoch']) {
            cached = signed;
          }
        } catch (_) {
          // Fall back to the release bootstrap. Never trust raw saved URLs.
        }
      }
    }
    Object? lastError;
    final origins = <Uri>{
      ?previousActive,
      if (cached != null)
        for (final node in cached['business_nodes'] as List)
          _endpoint(node as Map),
      ...bootstrapUris,
    }.toList(growable: false);
    // An old discovery site may still serve a signed but superseded list.
    // If no leader was verified, begin the next sweep at a different origin.
    final start = origins.indexWhere((uri) => uri == _nextDiscoveryOrigin);
    for (var i = 0; i < origins.length; i++) {
      final index = (max(0, start) + i) % origins.length;
      final endpoint = origins[index];
      try {
        final raw = await _request(
          endpoint,
          'GET',
          'v2/cluster/config',
          null,
          onRetry: markRetry,
        );
        final config = native({
          'op': 'verify_config',
          'config': raw,
          'admin_public': adminPublic,
          'now': _now().toString(),
        });
        if (config['cluster_id'] != clusterId) {
          throw const FormatException('Bootstrap returned another cluster');
        }
        final stored = await store.clusterState(config['cluster_id'] as String);
        final old = stored == null
            ? null
            : (stored['watermark'] as Map).cast<String, Object?>();
        if (old != null &&
            old['config_epoch'] == config['config_epoch'] &&
            stored?['config'] is Map &&
            (stored!['config'] as Map)['signature'] != config['signature']) {
          throw const FormatException('Conflicting signed membership');
        }
        final sameGeneration =
            old?['control_generation'] == config['control_generation'];
        final watermark = <String, Object?>{
          'cluster_id': config['cluster_id'],
          'control_generation': config['control_generation'],
          'config_epoch': config['config_epoch'],
          'leader_term': sameGeneration ? old!['leader_term'] : '0',
        };
        await store.saveClusterState({
          'config': config,
          'watermark': watermark,
        });
        _nextDiscoveryOrigin = origins[(index + 1) % origins.length];
        _config = config;
        _watermark = watermark;
        return;
      } catch (error) {
        markRetry();
        lastError = error;
      }
    }
    throw RelayHaException(
      'NOT_READY',
      detail: 'Cannot verify cluster configuration: $lastError',
    );
  }

  Map<String, Object?> _sign({
    required String requestKind,
    required String actorId,
    required String operationId,
    required String identityJson,
    required Map<String, Object?> body,
  }) {
    if (requestKind == 'lookup_device_roster' ||
        requestKind == 'publish_device_roster') {
      final features = _leaderStatus?['capabilities'];
      if (features is! List || !features.contains('account-devices')) {
        throw const RelayHaException(
          'ACCOUNT_DEVICES_UNAVAILABLE',
          detail: '当前中继尚未支持多设备账户，请等待中继升级后重试。',
        );
      }
    }
    final config = _config!;
    final bodyBase64 = base64Url
        .encode(utf8.encode(jsonEncode(body)))
        .replaceAll('=', '');
    return native({
      'op': 'sign_request',
      'identity_json': identityJson,
      'body_b64': bodyBase64,
      'auth': {
        'protocol_version': 2,
        'cluster_id': config['cluster_id'],
        'control_generation': config['control_generation'],
        'config_epoch': config['config_epoch'],
        'actor_id': actorId,
        'operation_id': operationId,
        'nonce': _nonce(),
        'requested_at': _now().toString(),
        'request_kind': requestKind,
        'body_sha256': native({'op': 'hash', 'body_b64': bodyBase64})['sha256'],
        'signature': '',
      },
    });
  }

  /// Advisory only. Never renew a lease, write the database, switch leaders or
  /// apply mailbox content on the long-poll path. Normal sync owns those steps.
  Future<({String revision, bool changed})?> waitForMailbox({
    required String actorId,
    required String identityJson,
    required String revision,
  }) async {
    final endpoint = _active;
    final status = _leaderStatus;
    if (endpoint == null ||
        status == null ||
        BigInt.parse(status['expires_at'] as String) <= BigInt.from(_now())) {
      return null;
    }
    final signed = _sign(
      requestKind: 'pull_mailbox',
      actorId: actorId,
      operationId: 'wait-${_nonce()}',
      identityJson: identityJson,
      body: {'revision': revision, 'wait_ms': 4500},
    );
    final response = await _requestOnce(
      endpoint,
      'POST',
      'v2/mailbox/${Uri.encodeComponent(actorId)}/wait',
      signed,
      http: _waitHttp ??= HttpClient()
        ..connectionTimeout = _http.connectionTimeout,
      maxResponseBytes: 4096,
    );
    final next = response['revision'];
    final changed = response['changed'];
    if (response.length != 3 ||
        response['protocol_version'] != 2 ||
        next is! String ||
        !_mailboxRevision.hasMatch(next) ||
        changed is! bool ||
        changed != (next != revision)) {
      throw const FormatException('Invalid HA mailbox wakeup');
    }
    return (revision: next, changed: changed);
  }

  Future<Map<String, Object?>> request({
    required String path,
    required String requestKind,
    required String actorId,
    required String operationId,
    required String identityJson,
    required Map<String, Object?> body,
    String method = 'POST',
    RelayHaTiming? onTiming,
  }) async {
    if (!path.startsWith('v2/') ||
        path.contains('..') ||
        path.contains('://')) {
      throw const FormatException('Only v2 relative request paths are allowed');
    }
    var rediscover = false;
    for (var attempt = 0; attempt < 2; attempt++) {
      final timer = onTiming == null ? null : (Stopwatch()..start());
      await discover(force: rediscover, onTiming: onTiming);
      onTiming?.call('pull_discovery_ms', timer!.elapsedMilliseconds);
      // Another child of a parallel send may already be replacing the
      // leader. Join that discovery rather than signing for a stale lease.
      final endpoint = _active;
      final lease = _leaderStatus;
      if (endpoint == null || lease == null) {
        rediscover = true;
        continue;
      }
      final signed = _sign(
        requestKind: requestKind,
        actorId: actorId,
        operationId: operationId,
        identityJson: identityJson,
        body: body,
      );
      try {
        timer?.reset();
        try {
          return await _request(endpoint, method, path, signed);
        } finally {
          onTiming?.call('pull_http_ms', timer!.elapsedMilliseconds);
        }
      } catch (error) {
        if (attempt == 0 && error is RelayHaException && _canRetryBusy(error)) {
          // Preserve the operation ID and body; busy is not a leadership change.
          await Future<void>.delayed(_busyDelay(error));
          continue;
        }
        if (error is! RelayHaException ||
            !error.permitsFailover ||
            attempt == 1) {
          rethrow;
        }
        // An explicit store backoff also applies when the next request
        // needs fresh leadership evidence. Long waits belong to the outbox.
        if (path == 'v2/envelopes' &&
            error.code == 'REPLICA_UNAVAILABLE' &&
            error.retryAfter != null &&
            error.retryAfter! > Duration.zero) {
          if (error.retryAfter! > const Duration(seconds: 2)) rethrow;
          await Future<void>.delayed(error.retryAfter!);
        }
        // A delayed failure from the old node must not invalidate a newer
        // authenticated leader installed by a concurrent request.
        if (identical(lease, _leaderStatus)) {
          state = RelayConnectionState.suspect;
          _leaderStatus = null;
          rediscover = true;
        }
      }
    }
    throw const RelayHaException('NOT_READY');
  }

  Future<Map<String, Object?>> _request(
    Uri endpoint,
    String method,
    String path,
    Map<String, Object?>? body, {
    void Function()? onRetry,
  }) async {
    try {
      return await _requestOnce(endpoint, method, path, body);
    } on RelayHaException catch (error) {
      if (method != 'GET' || !_canRetryBusy(error)) rethrow;
      onRetry?.call();
      await Future<void>.delayed(_busyDelay(error));
      return _requestOnce(endpoint, method, path, body);
    }
  }

  static bool _canRetryBusy(RelayHaException error) =>
      error.code == 'RATE_LIMITED' &&
      (error.retryAfter == null ||
          error.retryAfter! <= const Duration(seconds: 2));

  static Duration _busyDelay(RelayHaException error) =>
      error.retryAfter != null && error.retryAfter! > Duration.zero
      ? error.retryAfter!
      : const Duration(seconds: 1);

  static const _rosterPath = 'v2/accounts/devices/lookup';
  final _rosterClock = Stopwatch()..start();
  Duration _rosterRetryAt = Duration.zero;

  Duration? _statusRetryAfter(HttpHeaders headers) {
    final values = headers[HttpHeaders.retryAfterHeader];
    if (values == null || values.length != 1) return null;
    final raw = values.single.trim();
    final seconds = int.tryParse(raw);
    if (seconds != null) return seconds < 0 ? null : Duration(seconds: seconds);
    try {
      final until = HttpDate.parse(raw).millisecondsSinceEpoch;
      return Duration(milliseconds: max(0, until - _now()));
    } on Exception {
      return null;
    }
  }

  Future<Map<String, Object?>> _requestOnce(
    Uri endpoint,
    String method,
    String path,
    Map<String, Object?>? body, {
    HttpClient? http,
    int maxResponseBytes = 16 * 1024 * 1024,
    Duration? statusProbe,
  }) async {
    if (path == _rosterPath) {
      final remaining = _rosterRetryAt - _rosterClock.elapsed;
      if (remaining > Duration.zero) {
        throw RelayHaException('HTTP_503', retryAfter: remaining);
      }
    }
    final encodedBody = body?['body_b64'];
    final timeout = statusProbe ??
        ((encodedBody is String && encodedBody.length > 350000) ||
            path.endsWith('/pull')
        ? const Duration(seconds: 60)
        : const Duration(seconds: 8));
    try {
      final request = _transportOverride;
      if (request != null) {
        return await request(endpoint, method, path, body).timeout(timeout);
      }
      return await _httpRequest(
        http ?? _http,
        endpoint,
        method,
        path,
        body,
        timeout,
        maxResponseBytes,
        statusProbe != null,
      ).timeout(timeout);
    } on TimeoutException {
      if (statusProbe != null) throw const _StatusProbeTimeout();
      throw const RelayHaException('TRANSPORT_ERROR', detail: 'Timed out');
    } on SocketException {
      throw const RelayHaException(
        'TRANSPORT_ERROR',
        detail: 'Connection unavailable',
      );
    } on HttpException {
      throw const RelayHaException(
        'TRANSPORT_ERROR',
        detail: 'Invalid HTTP response',
      );
    }
  }

  /// The signed request is already fully buffered. Send its exact UTF-8
  /// length without chunk framing or a separate terminating chunk.
  static void writeJsonBody(HttpClientRequest request, Map<String, Object?> body) {
    final encoded = utf8.encode(jsonEncode(body));
    request.headers.contentType = ContentType.json;
    request.contentLength = encoded.length;
    request.add(encoded);
  }

  Future<Map<String, Object?>> _httpRequest(
    HttpClient http,
    Uri endpoint,
    String method,
    String path,
    Map<String, Object?>? body,
    Duration timeout,
    int maxResponseBytes,
    bool statusProbe,
  ) async {
    HttpClientRequest? pending;
    var timedOut = false;
    final deadline = Timer(timeout, () {
      timedOut = true;
      pending?.abort(TimeoutException('HA request deadline'));
    });
    try {
      final request = await http.openUrl(method, endpoint.resolve(path));
      pending = request;
      if (timedOut) {
        request.abort();
        throw TimeoutException('HA request deadline');
      }
      request.followRedirects = false;
      request.headers.set(HttpHeaders.acceptHeader, 'application/json');
      if (body != null) writeJsonBody(request, body);
      final response = await request.close();
      // Defer this lookup across sync passes without blocking mailbox pulls.
      // A slow or non-JSON proxy body must not cause immediate rediscovery.
      final unavailable = path == _rosterPath &&
          response.statusCode == HttpStatus.serviceUnavailable;
      final defer = unavailable ? _statusRetryAfter(response.headers) : null;
      if (defer != null && defer > Duration.zero) {
        final until = _rosterClock.elapsed + defer;
        if (until > _rosterRetryAt) _rosterRetryAt = until;
        try {
          response.listen(null).cancel().ignore();
        } catch (_) {
          // Preserve the server's deadline even on a closed stream.
        }
        throw RelayHaException('HTTP_503', retryAfter: defer);
      }
      if (statusProbe && response.statusCode == HttpStatus.tooManyRequests) {
        // The admission decision is already final. A proxy's oversized or
        // hanging body (even slow cancellation) must not turn it into a
        // probe timeout followed by another discovery.
        final retryAfter = _statusRetryAfter(response.headers);
        try {
          response.listen(null).cancel().ignore();
        } catch (_) {
          // A closed stream cannot override the rate limit either.
        }
        throw RelayHaException('RATE_LIMITED', retryAfter: retryAfter);
      }
      if (response.contentLength > maxResponseBytes) {
        await response.listen(null).cancel();
        request.abort();
        throw const FormatException('HA response exceeds size limit');
      }
      final bytes = BytesBuilder(copy: false);
      await for (final chunk in response.timeout(const Duration(seconds: 15))) {
        if (bytes.length + chunk.length > maxResponseBytes) {
          request.abort();
          throw const FormatException('HA response exceeds size limit');
        }
        bytes.add(chunk);
      }
      if (response.statusCode == HttpStatus.tooManyRequests &&
          path.endsWith('/wait')) {
        // Admission to the long-poll pool is separate from mailbox reads.
        // A proxy can also return plain text, so consume Retry-After first.
        final seconds = int.tryParse(
          response.headers.value(HttpHeaders.retryAfterHeader) ?? '',
        );
        throw RelayHaException(
          'RATE_LIMITED',
          retryAfter: seconds == null ? null : Duration(seconds: seconds),
        );
      }
      // A stopped tunnel can produce an empty or HTML proxy error. Retry the
      // original operation only after rediscovery. Respect explicit backoff
      // and any structured application error returned by the service.
      final gatewayFailure =
          (response.statusCode == HttpStatus.badGateway ||
              response.statusCode == HttpStatus.serviceUnavailable ||
              response.statusCode == HttpStatus.gatewayTimeout) &&
          response.headers[HttpHeaders.retryAfterHeader] == null;
      Object? decoded;
      try {
        decoded = decodeRelayJson(utf8.decode(bytes.takeBytes()));
      } on FormatException {
        if (!gatewayFailure) rethrow;
        throw const RelayHaException('TRANSPORT_ERROR');
      }
      if (gatewayFailure && (decoded is! Map || decoded['code'] == null)) {
        throw const RelayHaException('TRANSPORT_ERROR');
      }
      if (decoded is! Map) {
        throw const FormatException('HA response must be an object');
      }
      final json = decoded.cast<String, Object?>();
      if (response.statusCode < 200 || response.statusCode >= 300) {
        final seconds = int.tryParse(
          response.headers.value(HttpHeaders.retryAfterHeader) ?? '',
        );
        throw RelayHaException(
          json['code']?.toString() ?? 'HTTP_${response.statusCode}',
          reasonCode: (json['reason_code'] ?? json['reason'])?.toString(),
          retryAfter: seconds == null ? null : Duration(seconds: seconds),
          detail: json['detail']?.toString() ?? '',
        );
      }
      return json;
    } finally {
      deadline.cancel();
    }
  }

  static String _nonce() {
    final random = Random.secure();
    return base64Url
        .encode(List<int>.generate(32, (_) => random.nextInt(256)))
        .replaceAll('=', '');
  }
}
