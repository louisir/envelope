import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:envelope_app/android_db_store.dart';
import 'package:envelope_app/android_mailbox_wakeup.dart';
import 'package:envelope_app/android_relay_ha_adapter.dart';
import 'package:envelope_app/android_relay_ha_client.dart';
import 'package:envelope_app/android_relay_ha_store.dart';
import 'package:envelope_app/envelope_native.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

class _Headers extends Fake implements HttpHeaders {
  _Headers([this.retryAfter = '17']);
  final String? retryAfter;
  @override
  ContentType? contentType;

  @override
  void set(String name, Object value, {bool preserveHeaderCase = false}) {}

  @override
  List<String>? operator [](String name) =>
      name == HttpHeaders.retryAfterHeader && retryAfter != null ? [retryAfter!] : null;
}

class _BufferedRequest extends Fake implements HttpClientRequest {
  @override
  final HttpHeaders headers = _Headers();
  @override
  int contentLength = -1;
  final writes = <List<int>>[];
  @override
  void add(List<int> data) {
    expect(contentLength, data.length);
    writes.add(data);
  }
}

class _ProbeHttp extends Fake implements HttpClient {
  _ProbeHttp(this.reply, {this.allowPost = false});
  final Future<HttpClientResponse> Function(Uri url) reply;
  final bool allowPost;

  @override
  Duration? connectionTimeout;

  @override
  Future<HttpClientRequest> openUrl(String method, Uri url) async {
    expect(method, allowPost ? anyOf('GET', 'POST') : equals('GET'));
    return _ProbeRequest(() => reply(url));
  }

  @override
  void close({bool force = false}) {}
}

class _ProbeRequest extends _BufferedRequest {
  _ProbeRequest(this.reply);
  final Future<HttpClientResponse> Function() reply;

  @override
  set followRedirects(bool value) {}

  @override
  Future<HttpClientResponse> close() => reply();

  @override
  void abort([Object? exception, StackTrace? stackTrace]) {}
}

class _ProbeResponse extends StreamView<List<int>> implements HttpClientResponse {
  _ProbeResponse.gateway(this.statusCode, String body)
      : contentLength = -1,
        headers = _Headers(null),
        super(Stream.value(utf8.encode(body)));

  _ProbeResponse.ok(Map<String, Object?> data)
      : statusCode = HttpStatus.ok,
        contentLength = -1,
        headers = _Headers(),
        super(Stream.value(utf8.encode(jsonEncode(data))));

  _ProbeResponse.unavailable(super.stream, String retryAfter)
      : statusCode = HttpStatus.serviceUnavailable,
        contentLength = -1,
        headers = _Headers(retryAfter);

  _ProbeResponse.busy(super.stream, this.contentLength, String retryAfter)
      : statusCode = HttpStatus.tooManyRequests,
        headers = _Headers(retryAfter);

  @override
  final int statusCode;

  @override
  final int contentLength;

  @override
  final HttpHeaders headers;

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _ProbeStore extends Fake implements AndroidRelayHaStore {
  _ProbeStore(this.db, this.beforeSave);
  final AndroidRelayHaStore db;
  final Future<void> Function() beforeSave;

  @override
  Future<Map<String, Object?>?> clusterState(String clusterId) =>
      db.clusterState(clusterId);

  @override
  Future<void> saveClusterState(Map<String, Object?> state) async {
    await beforeSave();
    await db.saveClusterState(state);
  }
}

class _ResultSigner extends Fake implements EnvelopeNative {
  @override
  Map<String, Object?> haV2(Map<String, Object?> request) => {
    ...Map<String, Object?>.from(request['result'] as Map),
    'signature': 'test-signature',
  };
}

// An empty first page with no continuation must not issue another cursor
// read. No writes are expected in this case.
class _EmptyMailbox extends Fake implements AndroidRelayHaStore {
  var reads = 0;

  @override
  Future<String?> mailboxCursor(String recipientKeyId) async {
    expect(recipientKeyId, 'receiver');
    reads++;
    return null;
  }
}

class _EmptyMailboxDb extends Fake implements AndroidDbStore {
  @override
  final _EmptyMailbox relayHa = _EmptyMailbox();
}

class _PullVerifier extends Fake implements EnvelopeNative {
  int verified = 0;
  @override
  Map<String, Object?> haV2(Map<String, Object?> request) {
    if (request['op'] == 'hash') return {'sha256': 'digest'};
    expect(request['op'], 'verify_receipt');
    verified++;
    return {};
  }
}

void main() {
  sqfliteFfiInit();
  late Directory directory;
  late AndroidDbStore db;
  late AndroidRelayHaClient client;
  final config = <String, Object?>{
    'cluster_id': 'cluster',
    'control_generation': '1',
    'config_epoch': '1',
    'not_after': '99999',
    'business_nodes': [
      {'node_id': 's1', 'public_url': 'https://primary.test/'},
      {'node_id': 's2', 'public_url': 'https://backup.test/'},
    ],
  };
  // Isolates client orchestration from native cryptography, which uses the
  // shared Rust vectors. Every acceptance here still goes through this seam.
  Map<String, Object?> verify(Map<String, Object?> request) {
    if (request['op'] == 'verify_config') {
      return Map.from(request['config'] as Map);
    }
    if (request['op'] == 'verify_status') {
      final status = (request['status'] as Map).cast<String, Object?>();
      if (status['nonce'] != request['nonce']) {
        throw const FormatException('bad nonce');
      }
      return {
        'status': status,
        'watermark': {
          'cluster_id': 'cluster',
          'control_generation': '1',
          'config_epoch': '1',
          'leader_term': status['leader_term'],
        },
      };
    }
    if (request['op'] == 'hash') return {'sha256': 'digest'};
    if (request['op'] == 'sign_request') return request;
    throw StateError('Unexpected native operation');
  }

  Map<String, Object?> status(
    Uri node,
    String path, {
    String role = 'leader',
    String term = '1',
  }) => {
    'node_id': node.host == 'primary.test' ? 's1' : 's2',
    'role': role,
    'mode': 'normal',
    'ready': role == 'leader',
    'leader_term': term,
    'nonce': Uri.parse(path).queryParameters['nonce'],
    'capabilities': ['account-devices', 'intro', 'mailbox', 'route'],
    'expires_at': '5000',
  };
  setUp(() async {
    directory = await Directory.systemTemp.createTemp('envelope-ha-network-');
    db = AndroidDbStore.forTesting(
      databaseFactory: databaseFactoryFfi,
      databaseDirectory: directory.path,
    );
    await db.init('test-only');
  });
  tearDown(() async {
    client.close();
    await db.close();
    await directory.delete(recursive: true);
  });

  AndroidRelayHaClient makeClient(
    RelayHaTransport transport, {
    int Function()? now,
  }) => AndroidRelayHaClient(
    adminPublic: 'pinned',
    clusterId: 'cluster',
    bootstrapUrls: ['https://primary.test/'],
    native: verify,
    store: db.relayHa,
    transport: transport,
    now: now ?? () => 1000,
  );

  test('signed membership grows, shrinks and survives losing every bundled origin', () async {
    var epoch = 1;
    var members = [1, 2];
    final statuses = <String>[];
    final sources = <String>[];
    var replay = false;
    var conflicting = false;
    AndroidRelayHaClient open() => AndroidRelayHaClient(
      adminPublic: 'pinned',
      clusterId: 'cluster',
      bootstrapUrls: ['https://s1.test/'],
      native: (command) {
        final checked = verify(command);
        if (command['op'] == 'verify_status') {
          expect((command['watermark'] as Map)['config_epoch'], '$epoch');
          (checked['watermark'] as Map)['config_epoch'] = '$epoch';
        }
        return checked;
      },
      store: db.relayHa,
      now: () => 1000,
      transport: (uri, method, path, body) async {
        if (path.endsWith('/config')) {
          sources.add(uri.host);
          if (epoch >= 5 && uri.host == 's1.test') {
            throw const RelayHaException('TRANSPORT_ERROR');
          }
          return {
            ...config,
            'config_epoch': replay ? '1' : '$epoch',
            'signature': conflicting ? 'conflicting' : 'sig-$epoch',
            'business_nodes': [
              for (final n in members)
                {'node_id': 's$n', 'public_url': 'https://s$n.test'},
            ],
          };
        }
        statuses.add(uri.host);
        final id = uri.host.split('.').first;
        final leader = members.last;
        return {
          ...status(uri, path, term: (40 + epoch).toString(),
              role: id == 's$leader' ? 'leader' : 'follower'),
          'node_id': id,
        };
      },
    );
    client = open();
    for (final ids in [[1, 2], [1, 2, 3], [1, 2, 3, 4], [1, 2, 3, 4, 5, 6], [5, 6]]) {
      members = ids;
      statuses.clear();
      final discovered = await client.discover(force: true);
      final leader = ids.last;
      expect(discovered['node_id'], 's$leader');
      expect(statuses.every((host) => ids.any((n) => host == 's$n.test')), isTrue);
      expect(client.activeBaseUri, Uri.parse('https://s$leader.test/'));
      epoch++;
    }
    client.close();
    epoch--;
    client = open();
    sources.clear();
    expect((await client.discover())['node_id'], 's6');
    expect(sources.first, 's5.test');
    statuses.clear();
    replay = true;
    await expectLater(client.discover(force: true), throwsA(isA<RelayHaException>()));
    replay = false;
    conflicting = true;
    await expectLater(client.discover(force: true), throwsA(isA<RelayHaException>()));
    expect(statuses, isEmpty);
    expect((await db.relayHa.clusterState('cluster'))!['watermark'],
        containsPair('config_epoch', '5'));
  });

  test('relay writes the exact signed JSON bytes with a fixed UTF-8 length', () {
    client = makeClient((_, _, _, _) async => fail('no request expected'));
    final request = _BufferedRequest();
    final body = {
      'auth': {'signature': 'abcdef', 'display': '中文📩'},
      'body_b64': 'AQID',
    };
    AndroidRelayHaClient.writeJsonBody(request, body);
    expect(request.headers.contentType, ContentType.json);
    expect(request.contentLength, greaterThan(jsonEncode(body).length));
    expect(utf8.decode(request.writes.single), jsonEncode(body));
  });

  Map<String, Object?> unpack(Map<String, Object?> request) {
    final encoded = request['body_b64'] as String;
    return (jsonDecode(
      utf8.decode(base64Url.decode(base64Url.normalize(encoded))),
    ) as Map).cast<String, Object?>();
  }

  test('signed mailbox wake coalesces waits, permits sends and drops stale responses', () async {
    final replies = <Completer<Map<String, Object?>>>[];
    final requests = <Map<String, Object?>>[];
    final signed = <Map<String, Object?>>[];
    client = makeClient((node, method, path, body) async {
      if (path == 'v2/cluster/config') return config;
      if (method == 'GET') return status(node, path);
      if (path == 'v2/envelopes') return {'submitted': true};
      expect(node.host, 'primary.test');
      expect(method, 'POST');
      expect(path, 'v2/mailbox/receiver/wait');
      requests.add(unpack(body!));
      signed.add((body['auth'] as Map).cast<String, Object?>());
      replies.add(Completer());
      return replies.last.future;
    });
    final notifications = <int>[];
    final first = Completer<void>();
    final monitor = AndroidMailboxWakeup(() {
      notifications.add(requests.length);
      if (!first.isCompleted) first.complete();
    });
    addTearDown(monitor.stop);
    Future<void> arm() =>
        monitor.arm(client: client, actorId: 'receiver', identityJson: '{}');
    await arm();
    expect(requests, isEmpty, reason: 'only authenticated endpoints may wait');
    await client.discover();
    final pending = arm();
    await arm();
    expect(requests.single, {'revision': '', 'wait_ms': 4500});
    expect(signed.single['actor_id'], 'receiver');
    expect(signed.single['request_kind'], 'pull_mailbox');
    final submitted = await client.request(
      path: 'v2/envelopes',
      requestKind: 'store_envelope',
      actorId: 'receiver',
      operationId: 'send-1',
      identityJson: '{}',
      body: {},
    );
    expect(submitted['submitted'], true);
    replies.single.complete({
      'protocol_version': 2,
      'revision': 'a' * 64,
      'changed': true,
    });
    await pending;
    await first.future.timeout(const Duration(seconds: 3));
    expect(notifications, [1]);
    final quiet = arm();
    expect(requests.last['revision'], 'a' * 64);
    expect(signed.last['nonce'], isNot(signed.first['nonce']));
    replies.last.complete({
      'protocol_version': 2,
      'revision': 'a' * 64,
      'changed': false,
    });
    await quiet;
    final stale = arm();
    monitor.stop();
    replies.last.complete({
      'protocol_version': 2,
      'revision': 'd' * 64,
      'changed': true,
    });
    await stale;
    final resumed = arm();
    expect(requests.last['revision'], '');
    replies.last.complete({
      'protocol_version': 2,
      'revision': 'b' * 64,
      'changed': true,
    });
    await resumed;
    monitor.stop();
    await Future<void>.delayed(const Duration(milliseconds: 80));
    expect(notifications, [1]);
    expect(await db.relayHa.mailboxCursor('receiver'), isNull);
  });

  test(
    'a lease expiring during import requests one renewal without spinning',
    () async {
      var time = 1000;
      var waits = 0;
      var wakes = 0;
      client = makeClient((node, method, path, body) async {
        if (path == 'v2/cluster/config') return config;
        if (method == 'GET') {
          return {...status(node, path), 'expires_at': '${time + 4000}'};
        }
        waits++;
        return {'protocol_version': 2, 'revision': 'b' * 64, 'changed': true};
      }, now: () => time);
      final monitor = AndroidMailboxWakeup(() => wakes++);
      addTearDown(monitor.stop);
      Future<void> arm() =>
          monitor.arm(client: client, actorId: 'receiver', identityJson: '{}');
      await client.discover();
      time = 5001;
      await arm();
      await Future<void>.delayed(const Duration(milliseconds: 80));
      await arm();
      await Future<void>.delayed(const Duration(milliseconds: 80));
      expect(waits, 0);
      expect(wakes, 1);
      await client.discover();
      await arm();
      await Future<void>.delayed(const Duration(milliseconds: 80));
      expect(waits, 1);
      expect(wakes, 2);
    },
  );

  test('wake during send or active sync stays queued until both release, then coalesces', () async {
    var busy = true;
    var syncing = true;
    var wakes = 0;
    final monitor = AndroidMailboxWakeup(
      () => wakes++,
      canWake: () => !busy && !syncing,
    );
    addTearDown(monitor.stop);
    client = makeClient((node, method, path, body) async {
      if (path == 'v2/cluster/config') return config;
      if (method == 'GET') return status(node, path);
      return {'protocol_version': 2, 'revision': 'b' * 64, 'changed': true};
    });
    await client.discover();
    await monitor.arm(client: client, actorId: 'receiver', identityJson: '{}');
    await Future<void>.delayed(const Duration(milliseconds: 80));
    expect(wakes, 0);
    busy = false;
    monitor.flush();
    expect(wakes, 0);
    syncing = false;
    monitor.flush();
    monitor.flush();
    expect(wakes, 1);
    busy = true;
    monitor.signal();
    monitor.signal();
    busy = false;
    monitor.flush();
    expect(wakes, 2);
    syncing = true;
    monitor.signal();
    monitor.stop();
    syncing = false;
    monitor.flush();
    expect(wakes, 2, reason: 'a replaced identity discards old hints');
  });

  test('wait throttle, offline transport, malformed hints and old servers keep ordinary pull available', () async {
    var ordinarySyncs = 0;
    final monitor = AndroidMailboxWakeup(() => ordinarySyncs++);
    addTearDown(monitor.stop);
    var calls = 0;
    client = makeClient((node, method, path, body) async {
      if (path == 'v2/cluster/config') return config;
      if (method == 'GET') return status(node, path);
      if (path.endsWith('/pull')) return {'items': [], 'next_cursor': null};
      calls++;
      if (calls == 1) {
        throw const RelayHaException(
          'RATE_LIMITED',
          retryAfter: Duration(seconds: 9),
        );
      }
      if (calls == 2) throw const FormatException('not found');
      if (calls == 3) throw const SocketException('offline');
      if (calls == 4) {
        return {
          'protocol_version': 2,
          'revision': 'a' * 64,
          'changed': true,
          'payload': 'z' * 5000,
        };
      }
      return {'protocol_version': 2, 'revision': 'x' * 97, 'changed': true};
    });
    await client.discover();
    for (var i = 0; i < 5; i++) {
      monitor.stop();
      for (var j = 0; j < 2; j++) {
        await monitor.arm(
          client: client,
          actorId: 'receiver',
          identityJson: '{}',
        );
      }
      expect(calls, i + 1);
      await Future<void>.delayed(const Duration(milliseconds: 80));
      expect(ordinarySyncs, i);
      monitor.signal();
      expect(ordinarySyncs, i + 1);
    }
    final pull = await client.request(
      path: 'v2/mailbox/receiver/pull',
      requestKind: 'pull_mailbox',
      actorId: 'receiver',
      operationId: 'pull-1',
      identityJson: '{}',
      body: {'limit': 50},
    );
    expect(pull['items'], isEmpty);
  });

  test('an empty mailbox reads its cursor once and stops', () async {
    final mailbox = _EmptyMailboxDb();
    var requests = 0;
    client = makeClient((node, method, path, body) async {
      if (path == 'v2/cluster/config') return config;
      if (method == 'GET') return status(node, path);
      expect(path, 'v2/mailbox/receiver/pull');
      expect(unpack(body!)['cursor'], isNull);
      requests++;
      return {'items': [], 'next_cursor': null};
    });
    final adapter = AndroidRelayHaAdapter(
      'https://primary.test/',
      client: () async => client,
      database: () async => mailbox,
      identityJson: '{}',
      contactJson: '{}',
      actorId: 'receiver',
      native: _PullVerifier(),
      persistMultiDeviceInbox: true,
    );
    addTearDown(adapter.close);
    expect(await adapter.pullMultiDevicePages(), (
      pages: 1, count: 0, cursor: null, nextCursor: null,
    ));
    expect(requests, 1);
    expect(mailbox.relayHa.reads, 1);
  });

  for (final replacement in <String?>[null, 'another-page']) {
    test('a cursor changed to $replacement cannot start page two', () async {
      var committed = false;
      var replaced = false;
      final cursors = <String?>[];
      final verifier = _PullVerifier();
      client = makeClient((node, method, path, body) async {
        if (path == 'v2/cluster/config') return config;
        if (method == 'GET') return status(node, path);
        expect(path, 'v2/mailbox/receiver/pull');
        cursors.add(unpack(body!)['cursor'] as String?);
        return {
          'items': [
            {
              'binding': {
                'recipient_key_id': 'receiver',
                'sender_key_id': 'sender',
                'envelope_id': 'first',
                'envelope_sha256': 'digest',
                'not_after': '9999999999999',
              },
              'receipt': {},
              'envelope_b64': 'AQID',
            },
          ],
          'next_cursor': 'after-first',
        };
      });
      final adapter = AndroidRelayHaAdapter(
        'https://primary.test/',
        client: () async => client,
        database: () async {
          // Simulate a distinct transaction after the first durable page
          // and before the second page obtains its database handle.
          if (committed && !replaced) {
            expect(await db.relayHa.mailboxCursor('receiver'), 'after-first');
            await db.relayHa.saveMailboxPage(
              recipientKeyId: 'receiver',
              cursor: replacement,
              bindings: const [],
              enqueue: (_) async {},
            );
            replaced = true;
          }
          return db;
        },
        identityJson: '{}',
        contactJson: '{}',
        actorId: 'receiver',
        native: verifier,
        persistMultiDeviceInbox: true,
        onPullPage: (_, _, _) {
          committed = true;
        },
      );
      addTearDown(adapter.close);
      await expectLater(
        adapter.pullMultiDevicePages(),
        throwsA(isA<StateError>().having(
          (error) => error.message,
          'message',
          'Mailbox cursor changed between pages',
        )),
      );
      expect(replaced, isTrue);
      expect(cursors, [null]);
      expect(verifier.verified, 1);
      expect(await db.relayHa.mailboxCursor('receiver'), replacement);
      expect((await db.pendingMultiDeviceIncoming()).single['envelope_id'], 'first');
    });
  }

  test(
    'recovery drains at most two persisted pages without another timer tick',
    () async {
      final cursors = <String?>[];
      final verifier = _PullVerifier();
      client = makeClient((node, method, path, body) async {
        if (path == 'v2/cluster/config') return config;
        if (method == 'GET') return status(node, path);
        final input = unpack(body!);
        expect(input['limit'], 50);
        cursors.add(input['cursor'] as String?);
        return {
          'items': [
            if (cursors.length <= 2)
              for (var i = 0; i < 50; i++)
                {
                  'binding': {
                    'recipient_key_id': 'receiver',
                    'sender_key_id': 'sender',
                    'envelope_id': 'env-${cursors.length}-$i',
                    'envelope_sha256': 'digest',
                    'not_after': '9999999999999',
                  },
                  'receipt': {},
                  'envelope_b64': 'AQID',
                },
          ],
          'next_cursor': cursors.length < 3 ? 'page-${cursors.length}' : null,
        };
      });
      final adapter = AndroidRelayHaAdapter(
        'https://primary.test/',
        client: () async => client,
        database: () async => db,
        identityJson: '{}',
        contactJson: '{}',
        actorId: 'receiver',
        native: verifier,
        persistMultiDeviceInbox: true,
      );
      addTearDown(adapter.close);
      expect(await adapter.pullMultiDevicePages(), (
        pages: 2, count: 100, cursor: null, nextCursor: 'page-2',
      ));
      expect(verifier.verified, 100);
      expect((await db.pendingMultiDeviceIncoming()).length, 100);
      expect(cursors, [null, 'page-1']);
      expect(await db.relayHa.mailboxCursor('receiver'), 'page-2');
      expect(await adapter.pullMultiDevicePages(), (
        pages: 1, count: 0, cursor: 'page-2', nextCursor: null,
      ));
      expect(cursors, [null, 'page-1', 'page-2']);
      expect(await db.relayHa.mailboxCursor('receiver'), isNull);
    },
  );

  test('ACK skips conflicting results and rotates past a staged page after restart', () async {
    final submitted = <String>[];
    final blocked = <String>[];
    var secondPass = false;
    client = makeClient((node, method, path, body) async {
      if (path == 'v2/cluster/config') return config;
      if (method == 'GET') return status(node, path);
      final operation = (body!['auth'] as Map)['operation_id'] as String;
      submitted.add(operation);
      if (operation == 'result-id-0') {
        throw const RelayHaException('ID_CONFLICT');
      }
      if (operation == 'result-id-1') throw const RelayHaException('EXPIRED');
      return {
        'status': operation == 'result-id-2' || secondPass
            ? 'replicated'
            : 'staged_single',
      };
    });
    Future<int> ack() async {
      final adapter = AndroidRelayHaAdapter(
        'https://primary.test/',
        client: () async => client,
        database: () async => db,
        identityJson: '{}',
        contactJson: '{}',
        actorId: 'recipient',
        native: _ResultSigner(),
        onBlockedResult: (id, code) => blocked.add('$id-$code'),
      );
      try {
        return (await adapter.ackMailbox(
          recipientKeyId: 'recipient',
          ackRequestJson: '{}',
        )).deletedCount;
      } finally {
        adapter.close();
      }
    }

    for (var i = 0; i < 54; i++) {
      await db.relayHa.persistIncomingResult({
        'version': 2,
        'sender_key_id': 'sender',
        'recipient_key_id': 'recipient',
        'envelope_id': 'env-$i',
        'envelope_sha256': 'hash',
        'outcome': 'delivered',
        'reason_code': '',
        'received_at': '1000',
        'result_id': 'id-$i',
        'result_sequence': '1',
      }, persistBusiness: (_) async {});
    }
    expect(await ack(), 1);
    expect(blocked, ['env-0-ID_CONFLICT', 'env-1-EXPIRED']);
    expect(submitted, hasLength(50));
    await db.close();
    await db.init('test-only');
    submitted.clear();
    secondPass = true;
    expect(await ack(), 50);
    expect(submitted.first, 'result-id-50');
    expect(await ack(), 1);
    expect(await ack(), 0);
    expect(
      (await db.relayHa.pendingResults(onlyUnconfirmed: true))
          .map((r) => r['result_id']),
      unorderedEquals(['id-0', 'id-1']),
    );
    expect(blocked, hasLength(2));
  });

  test('three relays migrate a cached epoch and preserve a failed write', () async {
    final three = {
      ...config,
      'config_epoch': '2',
      'business_nodes': [
        ...config['business_nodes'] as List,
        {'node_id': 's3', 'public_url': 'https://third.test'},
      ],
    };
    await db.relayHa.saveClusterState({
      'config': config,
      'watermark': {
        'cluster_id': 'cluster', 'control_generation': '1',
        'config_epoch': '1', 'leader_term': '41',
      },
    });
    var leader = 's3';
    final writes = <String>[];
    final bodies = <Object?>[];
    final reads = <String>[];
    client = AndroidRelayHaClient(
      adminPublic: 'pinned',
      clusterId: 'cluster',
      bootstrapUrls: ['https://primary.test/', 'https://backup.test/', 'https://third.test/'],
      native: (command) {
        final result = verify(command);
        if (command['op'] == 'verify_status') {
          final old = command['watermark'] as Map;
          expect(old['config_epoch'], '2');
          expect(BigInt.parse(old['leader_term'] as String) >= BigInt.from(41), isTrue);
          (result['watermark'] as Map)['config_epoch'] = '2';
        }
        return result;
      },
      store: db.relayHa,
      now: () => 1000,
      transport: (uri, method, path, body) async {
        if (method == 'POST') {
          writes.add(uri.host);
          bodies.add(body!['body_b64']);
          expect((body['auth'] as Map)['operation_id'], 'fixed-operation');
          if (writes.length == 1) {
            leader = 's2';
            throw const RelayHaException('TRANSPORT_ERROR');
          }
          return {'accepted': true};
        }
        if (path.endsWith('/config')) reads.add(uri.host);
        if (uri.host == 'primary.test' ||
            (uri.host == 'third.test' && leader == 's2')) {
          throw const RelayHaException('TRANSPORT_ERROR');
        }
        if (path.endsWith('/config')) return three;
        final id = uri.host == 'third.test' ? 's3' : 's2';
        return {
          ...status(uri, path, term: leader == 's3' ? '42' : '43',
              role: id == leader ? 'leader' : 'follower'),
          'node_id': id,
        };
      },
    );
    expect((await client.discover())['node_id'], 's3');
    expect(client.activeBaseUri, Uri.parse('https://third.test/'));
    final response = await client.request(
      path: 'v2/envelopes', requestKind: 'store_envelope',
      actorId: 'sender', operationId: 'fixed-operation',
      identityJson: '{}', body: {'id': 'fixed'},
    );
    expect(response['accepted'], true);
    expect(writes, ['third.test', 'backup.test']);
    expect(bodies.first, bodies.last);
    expect(reads, ['primary.test', 'backup.test', 'third.test', 'primary.test', 'backup.test']);
    expect((await db.relayHa.clusterState('cluster'))!['watermark'],
        containsPair('leader_term', '43'));
  });

  for (final scenario in ['short skew', 'bad status', 'large skew']) {
    test('status verification never advances local time for $scenario', () async {
      var now = 1000;
      final attempts = <String, int>{};
      final inputs = <String, Object?>{};
      client = AndroidRelayHaClient(
        adminPublic: 'pinned',
        clusterId: 'cluster',
        bootstrapUrls: ['https://primary.test/'],
        store: db.relayHa,
        now: () => now,
        native: (command) {
          if (command['op'] == 'verify_status') {
            final nonce = command['nonce'] as String;
            final count = attempts.update(nonce, (c) => c + 1, ifAbsent: () => 1);
            expect(command['now'], '$now');
            expect(command['status'], same(inputs.putIfAbsent(nonce, () => command['status'])));
            if (count == 1 || scenario != 'short skew') {
              if (scenario == 'short skew') now += 100;
              throw const FormatException('unverified');
            }
          }
          return verify(command);
        },
        transport: (endpoint, method, path, body) async {
          if (path.endsWith('/config')) return config;
          return {
            ...status(endpoint, path),
            'issued_at': scenario == 'large skew' ? '4001' : '2001',
          };
        },
      );
      if (scenario == 'short skew') {
        expect((await client.discover())['ready'], isTrue);
      } else {
        await expectLater(client.discover(), throwsA(isA<RelayHaException>()));
        expect((await db.relayHa.clusterState('cluster'))?['active_base_uri'], isNull);
      }
      expect(attempts, isNotEmpty);
      expect(attempts.values, everyElement(scenario == 'large skew' ? 1 : 2));
    });
  }

  test('old relay declines roster operations before signing and keeps basic service', () async {
    var sends = 0;
    client = makeClient((endpoint, method, path, body) async {
      if (path.endsWith('/config')) return config;
      if (path.contains('/status?')) {
        return {...status(endpoint, path), 'capabilities': ['intro', 'mailbox', 'route']};
      }
      sends++;
      return {'ok': true};
    });
    for (final kind in ['lookup_device_roster', 'publish_device_roster']) {
      await expectLater(
        client.request(
          path: 'v2/accounts/devices', requestKind: kind, actorId: 'device',
          operationId: 'test', identityJson: '{}', body: {},
        ),
        throwsA(isA<RelayHaException>().having(
          (e) => e.code, 'code', 'ACCOUNT_DEVICES_UNAVAILABLE',
        )),
      );
    }
    expect(sends, 0);
    expect(client.activeBaseUri, Uri.parse('https://primary.test/'));
  });

  for (final delay in ['30', HttpDate.format(DateTime.fromMillisecondsSinceEpoch(31000, isUtc: true))]) {
    test('roster 503 honors $delay without reading a stalled body', () async {
      final stalled = StreamController<List<int>>();
      addTearDown(stalled.close);
      var lookups = 0;
      client = HttpOverrides.runZoned(
        () => AndroidRelayHaClient(
          adminPublic: 'pinned', clusterId: 'cluster',
          bootstrapUrls: ['https://primary.test/'],
          native: verify, store: db.relayHa, now: () => 1000,
        ),
        createHttpClient: (_) => _ProbeHttp((uri) async {
          if (uri.path.endsWith('/config')) return _ProbeResponse.ok(config);
          if (uri.path.endsWith('/status')) {
            return _ProbeResponse.ok(status(uri, uri.toString()));
          }
          if (uri.path.endsWith('/lookup')) {
            lookups++;
            return _ProbeResponse.unavailable(stalled.stream, delay);
          }
          return _ProbeResponse.ok({'items': []});
        }, allowPost: true),
      );
      for (var i = 0; i < 2; i++) {
        await expectLater(client.request(
          path: 'v2/accounts/devices/lookup', requestKind: 'lookup_device_roster',
          actorId: 'sender', operationId: 'retry-$i', identityJson: '{}', body: {},
        ), throwsA(isA<RelayHaException>()
            .having((e) => e.code, 'code', 'HTTP_503')
            .having((e) => e.retryAfter, 'delay', greaterThan(const Duration(seconds: 20)))));
      }
      expect(lookups, 1);
      expect(await client.request(
        path: 'v2/mailbox/pull', requestKind: 'mailbox_pull',
        actorId: 'sender', operationId: 'pull', identityJson: '{}', body: {},
      ), {'items': []});
    });
  }

  for (final (code, body) in [(502, ''), (503, '<html>offline</html>'), (504, '{}')]) {
    test('gateway $code requires fresh discovery before a single retry', () async {
      final writes = <String>[];
      var configs = 0;
      client = HttpOverrides.runZoned(
        () => AndroidRelayHaClient(
          adminPublic: 'pinned',
          clusterId: 'cluster',
          bootstrapUrls: ['https://primary.test/'],
          native: verify,
          store: db.relayHa,
          now: () => 1000,
        ),
        createHttpClient: (_) => _ProbeHttp((uri) async {
          if (uri.path.endsWith('/config')) {
            configs++;
            return _ProbeResponse.ok(config);
          }
          if (uri.path.endsWith('/status')) {
            final ready = uri.host == (writes.isEmpty ? 'primary.test' : 'backup.test');
            return _ProbeResponse.ok(
              status(uri, uri.toString(), role: ready ? 'leader' : 'follower'),
            );
          }
          writes.add(uri.host);
          if (writes.length == 1) return _ProbeResponse.gateway(code, body);
          return _ProbeResponse.ok({'accepted': true});
        }, allowPost: true),
      );
      final result = await client.request(
        path: 'v2/envelopes', requestKind: 'store_envelope',
        actorId: 'sender', operationId: 'fixed-op', identityJson: '{}', body: {},
      );
      expect(result['accepted'], true);
      expect(writes, ['primary.test', 'backup.test']);
      expect(configs, 2);
    });
  }

  test(
    'temporary busy recovers without changing the operation or rediscovering',
    () async {
      var configs = 0;
      var statuses = 0;
      final sent = <Map<String, Object?>>[];
      client = makeClient((node, method, path, body) async {
        if (path == 'v2/cluster/config') {
          configs++;
          return config;
        }
        if (method == 'GET') {
          if (++statuses == 1) {
            throw const RelayHaException(
              'RATE_LIMITED',
              retryAfter: Duration(milliseconds: 1),
            );
          }
          return status(node, path);
        }
        sent.add(body!);
        if (sent.length == 1) {
          throw const RelayHaException(
            'RATE_LIMITED',
            retryAfter: Duration(milliseconds: 1),
          );
        }
        return {'status': 'ok'};
      });
      final response = await client.request(
        path: 'v2/intro-sessions/test',
        requestKind: 'intro_publish',
        actorId: 'actor',
        operationId: 'original-operation',
        identityJson: '{}',
        body: {'session_id': 'test'},
      );
      expect(response['status'], 'ok');
      expect(statuses, 2);
      expect(configs, 1);
      expect(sent.length, 2);
      expect((sent[0]['auth'] as Map)['operation_id'], 'original-operation');
      expect((sent[1]['auth'] as Map)['operation_id'], 'original-operation');
      expect(sent[0]['body_b64'], sent[1]['body_b64']);
    },
  );

  for (final seconds in [1, 30]) {
    test('store respects replica Retry-After of $seconds seconds', () async {
      final sent = <Map<String, Object?>>[];
      final elapsed = Stopwatch();
      client = makeClient((node, method, path, body) async {
        if (path == 'v2/cluster/config') return config;
        if (method == 'GET') return status(node, path);
        sent.add(body!);
        if (sent.length == 1) {
          elapsed.start();
          throw RelayHaException(
            'REPLICA_UNAVAILABLE',
            retryAfter: Duration(seconds: seconds),
          );
        }
        elapsed.stop();
        return {'status': 'ok'};
      });
      final work = client.request(
        path: 'v2/envelopes',
        requestKind: 'store_envelope',
        actorId: 'actor',
        operationId: 'store-retry',
        identityJson: '{}',
        body: {'sample': 1},
      );
      if (seconds > 2) {
        await expectLater(work, throwsA(isA<RelayHaException>().having(
          (e) => e.retryAfter, 'retryAfter', Duration(seconds: seconds),
        )));
        expect(sent, hasLength(1));
      } else {
        expect((await work)['status'], 'ok');
        expect(elapsed.elapsedMilliseconds, greaterThanOrEqualTo(990));
        expect(sent, hasLength(2));
        expect(sent.first['body_b64'], sent.last['body_b64']);
        expect((sent.last['auth'] as Map)['operation_id'], 'store-retry');
      }
    });
  }

  test(
    'persistent busy stays bounded and is not reported as quorum loss',
    () async {
      var attempts = 0;
      client = makeClient((node, method, path, body) async {
        if (path == 'v2/cluster/config') return config;
        attempts++;
        throw const RelayHaException(
          'RATE_LIMITED',
          retryAfter: Duration(milliseconds: 1),
        );
      });
      await expectLater(
        client.discover(),
        throwsA(
          isA<RelayHaException>().having((e) => e.code, 'code', 'RATE_LIMITED'),
        ),
      );
      expect(attempts, 4); // two attempts per business node
      expect(client.activeBaseUri, isNull);
      expect(client.state, RelayConnectionState.suspect);
    },
  );

  test('a long Retry-After is honored without retrying early', () async {
    var attempts = 0;
    client = makeClient((node, method, path, body) async {
      if (path == 'v2/cluster/config') return config;
      attempts++;
      throw const RelayHaException(
        'RATE_LIMITED',
        retryAfter: Duration(seconds: 30),
      );
    });
    await expectLater(client.discover(), throwsA(isA<RelayHaException>()));
    expect(attempts, 2);
  });

  test('a temporarily unready leader is freshly verified once more', () async {
    var calls = 0;
    client = makeClient((node, method, path, body) async {
      if (path == 'v2/cluster/config') return config;
      calls++;
      final value = status(node, path);
      if (calls <= 2) {
        value['ready'] = false;
        value['mode'] = 'unavailable';
      }
      return value;
    });
    expect((await client.discover())['ready'], true);
    expect(calls, 3);
  });

  group('authenticated one-entry lag', () {
    var now = 1000;
    var configs = 0;
    var requests = 0;
    final probes = <String>[];
    final nonces = <String>{};
    final metrics = <String, int>{};
    void measure(String key, int value) =>
        metrics[key] = (metrics[key] ?? 0) + value;

    Future<void> warm(
      String variant, {
      HttpClientResponse? busy,
      Future<void> Function()? beforeProbeSave,
    }) async {
      now = 1000;
      configs = requests = 0;
      probes.clear();
      nonces.clear();
      metrics.clear();
      Future<Map<String, Object?>> serve(
        Uri node, String method, String path, Map<String, Object?>? body,
      ) async {
        if (path == 'v2/cluster/config') {
          configs++;
          if (variant == 'config' && configs > 1) {
            return {...config, 'not_after': '99998'};
          }
          if (variant == 'three') {
            return {
              ...config,
              'business_nodes': [
                ...config['business_nodes'] as List,
                {'node_id': 's3', 'public_url': 'https://third.test'},
              ],
            };
          }
          return config;
        }
        if (method != 'GET') {
          requests++;
          expect(path, 'v2/mailbox/receiver/pull');
          return {'ok': true};
        }
        expect(path, startsWith('v2/cluster/status?nonce='));
        expect(body, isNull);
        expect(nonces.add(Uri.parse(path).queryParameters['nonce']!), isTrue);
        final leader = node.host == 'primary.test';
        final row = {
          ...status(node, path, role: leader ? 'leader' : 'follower'),
          if (node.host == 'third.test') 'node_id': 's3',
          'leader_node_id': 's1',
          'reason_code': 'OK',
          'commit_index': '41',
          'applied_index': '41',
          'expires_at': '${now + 4000}',
        };
        if (configs == 1) {
          if (variant == 'degraded') row['mode'] = 'degraded';
          return row;
        }
        probes.add(node.host);
        final i = probes.length;
        if (configs == 2 && i <= 2) {
          if (i == 1 && variant == 'transport') {
            throw const RelayHaException('TRANSPORT_ERROR');
          }
          if (i == 1 && variant == 'auth') {
            throw const RelayHaException('AUTH_FAILED');
          }
          if (i == 1 && variant == 'rate') {
            throw const RelayHaException('RATE_LIMITED',
                retryAfter: Duration(seconds: 30));
          }
          if (variant == 'nonce' && !leader) row['nonce'] = 'invalid';
          if (variant == 'expired' && leader) row['expires_at'] = '$now';
          if (variant == 'term') row['leader_term'] = '2';
          if (variant == 'no-quorum') row['reason_code'] = 'NO_QUORUM';
          if (variant == 'lease') row['reason_code'] = 'NOT_READY';
          if (variant == 'changed-leader') row['leader_node_id'] = 's2';
        }
        if (configs == 2 && i == 3) {
          if (variant == 'probe-busy') {
            throw const RelayHaException('RATE_LIMITED',
                retryAfter: Duration(milliseconds: 1));
          }
          if (variant == 'probe-timeout') {
            await Future<void>.delayed(const Duration(milliseconds: 120));
          }
          if (variant == 'probe-extended') {
            await Future<void>.delayed(const Duration(milliseconds: 38));
          }
          if (variant == 'probe-transport') {
            throw const RelayHaException('TRANSPORT_ERROR', detail: 'Timed out');
          }
          if (variant == 'probe-nonce') row['nonce'] = 'bad-probe';
          if (variant == 'probe-term') row['leader_term'] = '2';
          if (variant == 'probe-expired') row['expires_at'] = '$now';
        }
        if (configs > 2 && (variant == 'term' || variant == 'probe-term')) {
          // The full retry cannot roll back an already persisted higher term.
          row['leader_term'] = '2';
        }
        final stalled =
            (configs == 2 && i <= (variant == 'three' ? 3 : 2)) ||
            variant == 'persistent';
        final head = variant == 'large-gap' ? '43' : '42';
        return {
          ...row,
          'commit_index': head,
          'applied_index': leader && stalled ? '41' : head,
          'mode': !leader || stalled
              ? 'unavailable'
              : variant == 'probe-degraded' && i == 3
              ? 'degraded'
              : 'normal',
          'ready': leader && !stalled,
        };
      }
      if (busy == null) {
        client = AndroidRelayHaClient(
          adminPublic: 'pinned',
          clusterId: 'cluster',
          bootstrapUrls: ['https://primary.test/'],
          native: (input) {
            if (variant == 'probe-verify-timeout' &&
                input['op'] == 'verify_status' &&
                configs == 2 &&
                probes.length == 3) {
              throw TimeoutException('verification stalled');
            }
            return verify(input);
          },
          store: beforeProbeSave == null
              ? db.relayHa
              : _ProbeStore(db.relayHa, () async {
                  if (configs == 2 && probes.length == 3) {
                    await beforeProbeSave();
                  }
                }),
          transport: serve,
          now: () => now,
        );
      } else {
        // Exercise the real HTTP header/body path without network traffic.
        client = HttpOverrides.runZoned(
          () => AndroidRelayHaClient(
            adminPublic: 'pinned',
            clusterId: 'cluster',
            bootstrapUrls: ['https://primary.test/'],
            native: verify,
            store: db.relayHa,
            now: () => now,
          ),
          createHttpClient: (_) => _ProbeHttp((url) async {
            final data = await serve(
              url, 'GET', url.toString().substring(url.origin.length + 1), null,
            );
            if (configs == 2 && probes.length == 3) return busy;
            return _ProbeResponse.ok(data);
          }),
        );
      }
      await client.discover();
      now = variant == 'long-idle' ? 11000 : 5001;
    }

    test('a complete three-node observation permits a short fresh probe', () async {
      await warm('three');
      final active = await client.discover(onTiming: measure);
      expect(active['node_id'], 's1');
      expect(probes, ['primary.test', 'backup.test', 'third.test', 'primary.test']);
      expect(metrics['pull_lag_ready'], 1);
      expect(configs, 2);
    });

    test('single fresh status probe restores the lease before one pull', () async {
      await warm('ready');
      final result = await client.request(
        path: 'v2/mailbox/receiver/pull',
        requestKind: 'pull_mailbox',
        actorId: 'receiver',
        operationId: 'one-pull',
        identityJson: '{}',
        body: {},
        onTiming: measure,
      );
      expect(result['ok'], true);
      expect(requests, 1);
      expect(configs, 2);
      expect(probes, ['primary.test', 'backup.test', 'primary.test']);
      expect(metrics['pull_discovery_runs'], 1);
      expect(metrics['pull_lag_probes'], 1);
      expect(metrics['pull_lag_ready'], 1);
      expect(metrics['pull_backoff_ms'], 40);
      expect(metrics['pull_discovery_ms'], isNonNegative);
      expect(metrics['pull_http_ms'], isNonNegative);
      expect(client.activeBaseUri?.host, 'primary.test');
      expect((await db.relayHa.clusterState('cluster'))!['watermark'],
          containsPair('leader_term', '1'));
    });

    test('38 ms status GET and slow watermark complete before one pull', () async {
      final saving = Completer<void>();
      final release = Completer<void>();
      await warm(
        'probe-extended',
        beforeProbeSave: () async {
          saving.complete();
          await release.future;
        },
      );
      final pull = client.request(
        path: 'v2/mailbox/receiver/pull',
        requestKind: 'pull_mailbox',
        actorId: 'receiver',
        operationId: 'one-pull',
        identityJson: '{}',
        body: {},
        onTiming: measure,
      );
      try {
        await saving.future.timeout(const Duration(seconds: 2));
        await Future<void>.delayed(const Duration(milliseconds: 120));
        expect(requests, 0);
        expect(client.activeBaseUri, isNull);
        expect(metrics, isNot(contains('pull_lag_ready')));
      } finally {
        release.complete();
      }
      expect((await pull)['ok'], true);
      expect(requests, 1);
      expect(configs, 2);
      expect(probes, ['primary.test', 'backup.test', 'primary.test']);
      expect(metrics['pull_discovery_runs'], 1);
      expect(metrics['pull_lag_probes'], 1);
      expect(metrics['pull_lag_ready'], 1);
      expect(metrics['pull_backoff_ms'], 40);
      expect(metrics['pull_lag_get_ms'], greaterThan(30));
      expect(metrics['pull_lag_probe_ms']! - metrics['pull_lag_get_ms']!,
          greaterThanOrEqualTo(110));
      expect(metrics, isNot(contains('pull_lag_timeout')));
    });

    for (final variant in ['nonce', 'auth', 'rate', 'transport', 'no-quorum']) {
      test('$variant prevents any supplemental probe', () async {
        await warm(variant);
        await expectLater(client.discover(onTiming: measure),
            throwsA(isA<RelayHaException>()));
        expect(client.activeBaseUri, isNull);
        expect(probes, hasLength(2));
        expect(metrics, isNot(contains('pull_lag_probes')));
        expect(requests, 0);
      });
    }

    for (final variant in ['term', 'config', 'changed-leader', 'large-gap',
        'expired', 'lease', 'long-idle', 'degraded']) {
      test('$variant retains the standard retry only', () async {
        await warm(variant);
        await client.discover(onTiming: measure);
        expect(probes, hasLength(3));
        expect(configs, 3);
        expect(metrics, isNot(contains('pull_lag_probes')));
        expect(metrics['pull_backoff_ms'], 500);
      });
    }

    test('one probe is never retried on rate limit', () async {
      await warm('probe-busy');
      await expectLater(client.discover(onTiming: measure),
          throwsA(isA<RelayHaException>().having(
            (error) => error.code, 'code', 'RATE_LIMITED',
          )));
      expect(client.activeBaseUri, isNull);
      expect(probes, hasLength(3));
      expect(configs, 2);
      expect(metrics['pull_lag_probes'], 1);
      expect(metrics['pull_lag_get_failed'], 1);
      expect(metrics, isNot(contains('pull_lag_timeout')));
    });

    for (final (length, retryAfter, expected) in [
      (-1, '17', const Duration(seconds: 17)),
      (1 << 26, '17', const Duration(seconds: 17)),
      (1, 'Thu, 01 Jan 1970 00:00:25 GMT', const Duration(milliseconds: 19999)),
    ]) {
      test('probe honors HTTP 429 before a stalled body of length $length', () async {
        final cancellation = Completer<void>();
        var cancelled = false;
        final body = StreamController<List<int>>(onCancel: () {
          cancelled = true;
          return cancellation.future;
        });
        try {
          await warm('headers', busy: _ProbeResponse.busy(body.stream, length, retryAfter));
          await expectLater(
            client.discover(onTiming: measure),
            throwsA(isA<RelayHaException>()
                .having((e) => e.code, 'code', 'RATE_LIMITED')
                .having((e) => e.retryAfter, 'delay', expected)),
          );
          expect(cancelled, isTrue);
          expect(configs, 2);
          expect(probes, hasLength(3));
          expect(client.activeBaseUri, isNull);
          expect(client.state, RelayConnectionState.suspect);
        } finally {
          cancellation.complete();
          unawaited(body.close());
        }
      });
    }

    for (final (variant, metric) in [
      ('probe-timeout', 'pull_lag_timeout'),
      ('probe-transport', 'pull_lag_get_failed'),
      ('probe-nonce', 'pull_lag_verify_failed'),
      ('probe-verify-timeout', 'pull_lag_verify_failed'),
      ('probe-save-timeout', 'pull_lag_save_failed'),
      ('probe-term', 'pull_lag_rejected'),
      ('probe-expired', 'pull_lag_rejected'),
      ('probe-degraded', 'pull_lag_rejected'),
    ]) {
      test('$variant cannot establish a lease before the full retry', () async {
        await warm(
          variant,
          beforeProbeSave: variant == 'probe-save-timeout'
              ? () async => throw TimeoutException('watermark stalled')
              : null,
        );
        final elapsed = Stopwatch()..start();
        await client.discover(onTiming: measure);
        expect(elapsed.elapsedMilliseconds, greaterThanOrEqualTo(490));
        expect(probes, hasLength(4));
        expect(configs, 3);
        expect(metrics['pull_lag_probes'], 1);
        expect(metrics, isNot(contains('pull_lag_ready')));
        expect(metrics[metric], 1);
        if (variant != 'probe-timeout') {
          expect(metrics, isNot(contains('pull_lag_timeout')));
        }
        expect(metrics['pull_backoff_ms'], lessThanOrEqualTo(500));
        expect(requests, 0);
      });
    }

    test('unresolved lag consumes the hint until a new ready result', () async {
      await warm('persistent');
      for (var i = 0; i < 2; i++) {
        await expectLater(client.discover(onTiming: measure),
            throwsA(isA<RelayHaException>()));
        expect(client.activeBaseUri, isNull);
      }
      expect(configs, 5);
      expect(probes, hasLength(9));
      expect(metrics['pull_lag_probes'], 1);
      expect(metrics['pull_lag_not_ready'], 1);
      expect(metrics, isNot(contains('pull_lag_failed')));
      expect(requests, 0);
    });
  });

  test('concurrent calls share discovery and configuration never sets active address', () async {
    var configCalls = 0;
    var statusCalls = 0;
    client = makeClient((node, method, path, body) async {
      if (path == 'v2/cluster/config') {
        configCalls++;
        return config;
      }
      statusCalls++;
      expect(client.activeBaseUri, isNull);
      await Future<void>.delayed(const Duration(milliseconds: 5));
      return status(node, path);
    });
    await Future.wait(List.generate(10, (_) => client.discover()));
    expect(configCalls, 1);
    expect(statusCalls, 1);
    expect(client.activeBaseUri, Uri.parse('https://primary.test/'));
    expect(client.state, RelayConnectionState.readyNormal);
    expect(
      (await db.relayHa.clusterState('cluster'))!['watermark'],
      containsPair('leader_term', '1'),
    );
  });

  test(
    'a late parallel request failure retains the newly authenticated lease',
    () async {
      final started = Completer<void>();
      final release = Completer<void>();
      var configs = 0;
      var failures = 0;
      client = makeClient((node, method, path, body) async {
        if (path == 'v2/cluster/config') {
          configs++;
          return config;
        }
        if (method == 'GET') return status(node, path, term: '$configs');
        if (failures++ == 0) {
          started.complete();
          await release.future;
          throw const RelayHaException('NOT_LEADER');
        }
        return {'accepted': true};
      });
      final sending = client.request(
        path: 'v2/envelopes',
        requestKind: 'store_envelope',
        actorId: 'sender',
        operationId: 'old-request',
        identityJson: '{}',
        body: {},
      );
      await started.future;
      await client.discover(force: true);
      release.complete();
      expect((await sending)['accepted'], true);
      expect(configs, 2);
    },
  );

  test(
    'NOT_LEADER reauthenticates configured backup with the same business body',
    () async {
      var failed = false;
      final bodies = <Object?>[];
      client = makeClient((node, method, path, body) async {
        if (path == 'v2/cluster/config') return config;
        if (path.startsWith('v2/cluster/status')) {
          return status(
            node,
            path,
            role: failed && node.host == 'primary.test' ? 'follower' : 'leader',
            term: failed ? '2' : '1',
          );
        }
        bodies.add(body!['body_b64']);
        if (!failed) {
          failed = true;
          throw const RelayHaException('NOT_LEADER');
        }
        expect(node.host, 'backup.test');
        return {'accepted': true};
      });
      final response = await client.request(
        path: 'v2/envelopes',
        requestKind: 'store_envelope',
        actorId: 'sender',
        operationId: 'fixed-operation',
        identityJson: '{}',
        body: {'id': 'fixed'},
      );
      expect(response['accepted'], true);
      expect(bodies, hasLength(2));
      expect(bodies[0], bodies[1]);
      expect(client.activeBaseUri!.host, 'backup.test');
    },
  );

  test(
    'rate limit and auth conflict never evade policy through another node',
    () async {
      var writes = 0;
      client = makeClient((node, method, path, body) async {
        if (path == 'v2/cluster/config') return config;
        if (path.startsWith('v2/cluster/status')) return status(node, path);
        writes++;
        throw const RelayHaException(
          'RATE_LIMITED',
          retryAfter: Duration(seconds: 30),
        );
      });
      await expectLater(
        client.request(
          path: 'v2/envelopes',
          requestKind: 'store_envelope',
          actorId: 'sender',
          operationId: 'fixed-operation',
          identityJson: '{}',
          body: {},
        ),
        throwsA(
          isA<RelayHaException>().having(
            (e) => e.retryAfter,
            'retryAfter',
            const Duration(seconds: 30),
          ),
        ),
      );
      expect(writes, 1);
    },
  );

  test('persisted higher term refuses stale leader after restart', () async {
    await db.relayHa.saveClusterState({
      'config': config,
      'watermark': {
        'cluster_id': 'cluster',
        'control_generation': '1',
        'config_epoch': '1',
        'leader_term': '7',
      },
    });
    client = makeClient(
      (node, method, path, body) async =>
          path == 'v2/cluster/config' ? config : status(node, path, term: '6'),
    );
    await expectLater(client.discover(), throwsA(isA<RelayHaException>()));
    expect(client.activeBaseUri, isNull);
    expect(
      (await db.relayHa.clusterState('cluster'))!['watermark'],
      containsPair('leader_term', '7'),
    );
  });
}
