import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/android_db_store.dart';
import 'package:envelope_app/android_multi_device.dart';
import 'package:envelope_app/android_p2p.dart';
import 'package:envelope_app/android_relay_ha_adapter.dart';
import 'package:envelope_app/android_relay_ha_store.dart';
import 'package:envelope_app/envelope_native.dart';
import 'package:envelope_app/relay_ha_json.dart';
import 'package:flutter/foundation.dart' show debugPrint;
import 'package:flutter_test/flutter_test.dart';

typedef Row = Map<String, Object?>;

Future<void> tcpInterop(
  AndroidMultiDevice client,
  EnvelopeNative native,
  AndroidDbStore db,
  Row peer,
  Row peerRoster,
  Row sibling,
  Future<void> Function(String, Row) publish,
  Future<Row> Function(String) receive,
) async {
  final state = client.state;
  final myKey = state.deviceKeyId;
  final myAccount = state.accountKeyId;
  final peerCert = multiDeviceMap((peerRoster['devices'] as List).single);
  final peerContact = multiDeviceMap(peerCert['device_contact']);
  final peerKey = peerContact['key_id'] as String;
  final peerId = peer['key_id'] as String;
  final selfKey = multiDeviceMap(sibling['device_contact'])['key_id'] as String;
  int now() => DateTime.now().millisecondsSinceEpoch;
  final ready = await receive('tcp-ready.json');
  final fixture = await receive('relay.json');
  final base = Uri.parse(fixture['s1_url'] as String);
  expect(base.scheme, 'http');
  expect(base.host, '127.0.0.1');
  expect(base.port, greaterThan(1024));
  final config = multiDeviceMap(fixture['config']);
  expect(config['cluster_id'], startsWith('lab-tcp-'));
  native.haV2({
    'op': 'verify_config',
    'config': config,
    'admin_public': fixture['admin_public'],
    'now': '${now()}',
  });
  final http = HttpClient()
    ..findProxy = ((_) => 'DIRECT')
    ..connectionTimeout = const Duration(seconds: 5);
  addTearDown(() => http.close(force: true));
  String encode(List<int> bytes) => base64Url.encode(bytes).replaceAll('=', '');
  Future<Row> post(String path, String kind, Row body, {String? op}) async {
    final bytes = utf8.encode(jsonEncode(body));
    final signed = native.haV2({
      'op': 'sign_request',
      'identity_json': state.deviceIdentityJson,
      'body_b64': encode(bytes),
      'auth': {
        'protocol_version': 2,
        'cluster_id': config['cluster_id'],
        'config_epoch': config['config_epoch'],
        'control_generation': config['control_generation'],
        'actor_id': myKey,
        'operation_id': op ?? multiDeviceId(),
        'nonce': multiDeviceId(),
        'requested_at': '${now()}',
        'request_kind': kind,
        'body_sha256': encode(sha256.convert(bytes).bytes),
        'signature': '',
      },
    });
    final req = await http.postUrl(base.resolve('/v2/$path'));
    req.followRedirects = false;
    req.headers.contentType = ContentType.json;
    req.add(utf8.encode(jsonEncode(signed)));
    final response = await req.close().timeout(const Duration(seconds: 10));
    final text = await response.transform(utf8.decoder).join();
    if (response.statusCode != 200) {
      throw StateError('relay $kind ${response.statusCode}');
    }
    return multiDeviceMap(decodeRelayJson(text));
  }

  final server = await ServerSocket.bind(InternetAddress.loopbackIPv4, 0);
  addTearDown(server.close);
  final connections = StreamIterator<Socket>(server);
  addTearDown(connections.cancel);
  final stamp = now();
  final ticket = AndroidP2pTicket(
    deviceId: state.deviceId,
    addrs: ['127.0.0.1'],
    port: server.port,
    createdAtUnixMs: stamp,
    expiresAtUnixMs: stamp + 120000,
  ).encode();
  final local = native.createDeviceEndpointUpdate(
    identityJson: state.deviceIdentityJson,
    deviceId: state.deviceId,
    p2pTicket: ticket,
    sessionId: multiDeviceId(),
    deviceListVersion: 2,
  );
  final registered = await post('devices/register', 'register_route', {
    'owner_contact': decodeRelayJson(local.ownerContactJson),
    'endpoint': decodeRelayJson(local.endpointJson),
    'expected_version': '0',
  });
  expect(registered['status'], 'replicated');
  await publish('tcp-android.json', {'port': server.port});
  for (int i = 0; i < 2; i++) {
    final plan = await receive('plan$i.json');
    final binding = multiDeviceMap(plan['binding']);
    final id = binding['envelope_id'] as String;
    expect(binding['recipient_key_id'], myKey);
    expect(binding['sender_key_id'], peerKey);
    expect(
      await connections.moveNext().timeout(const Duration(seconds: 10)),
      isTrue,
    );
    final socket = connections.current;
    late String original;
    late Row signed;
    Future<bool> commit(String payload) async {
      final opened = await client.open(
        senderDeviceKeyId: peerKey,
        expectedEnvelopeId: id,
        envelopeBase64: payload,
        contacts: [peer],
      );
      final event = multiDeviceMap(opened['event']);
      validateMultiDeviceApplicationEvent(event, myAccount);
      expect('$peerId:${event['logical_message_id']}', plan['logical']);
      final text = multiDeviceMap(event['payload'])['text'] as String;
      expect(text, 'tcp-w-$i');
      return db.commitMultiDeviceIncoming(
        opened: opened,
        envelopeBase64: payload,
        message: AndroidMessageRecord(
          envelopeId: '$peerId:${event['logical_message_id']}',
          conversationId: event['conversation_id'] as String,
          direction: 'incoming',
          peerKeyId: peerId,
          peerDisplayName: 'Peer',
          createdAtUnixMs: event['created_at_unix_ms'] as int,
          messageCounter: opened['message_counter'] as int,
          text: text,
          opaqueEnvelopeBase64: '',
          isRead: false,
        ),
      );
    }

    try {
      final bytes = await AndroidDeviceFrame.receive(socket)
          .timeout(const Duration(seconds: 8));
      original = encode(bytes);
      expect(encode(sha256.convert(bytes).bytes), binding['envelope_sha256']);
      expect(await commit(original), isTrue);
      await db.close();
      await db.init('interop-ephemeral');
      expect(
        (await db.getMessages()).where((m) => m.text == 'tcp-w-$i'),
        hasLength(1),
      );
      final desc = (await db.relayHa.pendingResults())
          .map(
            (e) =>
                multiDeviceMap(decodeRelayJson(e['descriptor_json'] as String)),
          )
          .singleWhere((e) => e['envelope_id'] == id);
      signed = native.haV2({
        'op': 'sign_result',
        'identity_json': state.deviceIdentityJson,
        'result': {...desc, 'signature': ''},
      });
      if (i == 0) {
        await AndroidDeviceFrame.acknowledge(socket, id, signed);
      } else {
        await publish('lost.json', {'id': id});
      }
    } finally {
      socket.destroy();
    }
    if (i == 0) continue;
    expect((await receive('stored.json'))['id'], id);
    final pulled = await post('mailbox/$myKey/pull', 'pull_mailbox', {
      'limit': 50,
      'cursor': null,
    });
    final item = multiDeviceMap((pulled['items'] as List).single);
    expect(item['binding'], binding);
    expect(item['envelope_b64'] == original, isTrue);
    native.haV2({
      'op': 'verify_receipt',
      'config': config,
      'admin_public': fixture['admin_public'],
      'binding': binding,
      'receipt': item['receipt'],
    });
    expect(await commit(item['envelope_b64'] as String), isFalse);
    await db.close();
    await db.init('interop-ephemeral');
    expect(
      (await db.getMessages()).where((m) => m.text == 'tcp-w-$i'),
      hasLength(1),
    );
    await post('mailbox/$myKey/results', 'record_result', {
      'recipient_contact': state.certificate!['device_contact'],
      'result': signed,
    }, op: signed['result_id'] as String);
    await publish('recovered.json', {'id': id});
  }
  await receive('reverse.json');
  for (int i = 0; i < 2; i++) {
    final lookup = await post('routes/lookup', 'lookup_route', {
      'owner_key_id': peerKey,
      'device_id': peerCert['device_id'],
    });
    final verified = native.haV2({
      'op': 'verify_device_endpoint',
      'contact': peerContact,
      'endpoint': lookup['endpoint'],
    });
    final destination = AndroidP2pTicket.parse(
      verified['p2p_ticket'] as String,
    );
    expect(destination.deviceId, peerCert['device_id']);
    expect(verified['device_id'], destination.deviceId);
    expect(verified['device_list_version'], peerRoster['roster_version']);
    expect(destination.addrs, ['127.0.0.1']);
    expect(destination.port, ready['port']);
    expect(destination.isExpired, isFalse);
    final accounts = [myAccount, peerId]..sort();
    final logical = multiDeviceId();
    final event = <String, Object?>{
      'version': 1,
      'logical_message_id': logical,
      'conversation_id': 'account:${accounts.join(':')}',
      'sender_account_id': myAccount,
      'recipient_account_id': peerId,
      'sender_device_id': state.deviceId,
      'sender_device_generation': state.certificate!['generation'],
      'event_kind': 'chat_text',
      'created_at_unix_ms': now(),
      'payload': {'text': 'tcp-a-$i', 'peer_account_contact': peer},
    };
    final sealed = await client.sealFanout(
      peer: peer,
      event: event,
      reserveCounter: db.reserveMessageCounter,
    );
    expect(
      sealed.map((row) => row['recipient_key_id']),
      unorderedEquals([peerKey, selfKey]),
    );
    final created = now();
    await db.stageMultiDeviceOutgoing(
      message: null,
      event: event,
      recipients: {
        for (final child in sealed)
          child['recipient_key_id'] as String: (
            account: child['recipient_key_id'] == peerKey ? peerId : myAccount,
            contact: jsonEncode(
              child['recipient_key_id'] == peerKey
                  ? peerContact
                  : sibling['device_contact'],
            ),
            binding: child['local_recipient_binding'] as String,
          ),
      },
      envelopes: [
        for (final child in sealed)
          RelayOutgoingEnvelope(
            clusterId: config['cluster_id'] as String,
            senderKeyId: myKey,
            recipientKeyId: child['recipient_key_id'] as String,
            envelopeId: child['envelope_id'] as String,
            operationId: 'send-${child['envelope_id']}',
            logicalMessageId: '$myAccount:$logical',
            envelopeBase64: child['envelope_b64'] as String,
            createdAt: created,
            notAfter: created + 60000,
          ),
      ],
    );
    await db.close();
    await db.init('interop-ephemeral');
    final staged = (await db.relayHa.pendingOutgoing())
        .where((p) => p['logical_message_id'] == '$myAccount:$logical')
        .toList();
    expect(staged, hasLength(2));
    final remote = staged.singleWhere((p) => p['recipient_key_id'] == peerKey);
    final mirror = staged.singleWhere((p) => p['recipient_key_id'] == selfKey);
    final id = remote['envelope_id'] as String;
    await publish('reverse-plan$i.json', {
      'binding': AndroidRelayHaAdapter.binding(remote),
      'id': id,
      'logical': '$myAccount:$logical',
      'sha256': remote['envelope_sha256'],
      'mirror': {'id': mirror['envelope_id'], 'body': mirror['envelope_b64']},
    });
    Future<void> apply(Row row, Row contact, String proof) async {
      await db.relayHa.applyRecipientResult(
        proof,
        verify: (json) async => native.haV2({
          'op': 'verify_result',
          'result': decodeRelayJson(json),
          'contact': contact,
          'binding': AndroidRelayHaAdapter.binding(row),
        }),
      );
      final stored = await db.relayHa.freshOutgoing(row);
      expect(stored!.row['delivery_state'], 'delivered');
    }

    final outgoing = await Socket.connect(
      InternetAddress.loopbackIPv4,
      destination.port,
      timeout: const Duration(seconds: 5),
    );
    try {
      final request = AndroidDeviceFrame.exchange(
        outgoing,
        base64Url.decode(base64Url.normalize(remote['envelope_b64'] as String)),
        id,
      ).timeout(const Duration(seconds: 10));
      if (i == 0) {
        await apply(remote, peerContact, await request);
      } else {
        await expectLater(request, throwsA(isA<AndroidP2pException>()));
      }
    } finally {
      outgoing.destroy();
    }
    if (i == 1) {
      expect((await receive('reverse-lost.json'))['id'], id);
      await db.close();
      await db.init('interop-ephemeral');
      final saved = (await db.relayHa.freshOutgoing(remote))!.row;
      final binding = AndroidRelayHaAdapter.binding(saved);
      expect(saved['delivery_state'], 'pending');
      expect(binding, AndroidRelayHaAdapter.binding(remote));
      expect(saved['envelope_b64'] == remote['envelope_b64'], isTrue);
      final receipt = await post('envelopes', 'store_envelope', {
        'binding': binding,
        'sender_contact': state.certificate!['device_contact'],
        'envelope_b64': saved['envelope_b64'],
        'created_at': saved['created_at'].toString(),
      }, op: saved['operation_id'] as String);
      native.haV2({
        'op': 'verify_receipt',
        'config': config,
        'admin_public': fixture['admin_public'],
        'binding': binding,
        'receipt': receipt,
      });
      await publish('reverse-stored.json', {'id': id});
      expect((await receive('reverse-recovered.json'))['id'], id);
      final status = await post('delivery/$myKey/status', 'delivery_status', {
        'bindings': [binding],
      });
      final item = multiDeviceMap((status['items'] as List).single);
      expect(item['binding'], binding);
      await apply(saved, peerContact, jsonEncode(item['result']));
    }
    final selfProof = await receive('mirror-proof$i.json');
    await apply(
      mirror,
      multiDeviceMap(sibling['device_contact']),
      jsonEncode(selfProof['result']),
    );
    await db.close();
    await db.init('interop-ephemeral');
    for (final row in staged) {
      expect(
        (await db.relayHa.freshOutgoing(row))!.row['delivery_state'],
        'delivered',
      );
    }
    await publish('reverse-done$i.json', {'id': id});
  }
  debugPrint(
    '[PASS] Flutter TCP 2 incoming, 2 outgoing, mailbox duplicate after reopen, 4 verified outbound results',
  );
}
