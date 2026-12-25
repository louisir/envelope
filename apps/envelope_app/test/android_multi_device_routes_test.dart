import 'dart:async';
import 'dart:convert';
import 'dart:ffi';
import 'dart:io';

import 'package:envelope_app/android_db_store.dart';
import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/android_multi_device.dart';
import 'package:envelope_app/android_multi_device_routes.dart';
import 'package:envelope_app/android_p2p.dart';
import 'package:envelope_app/android_relay_ha_client.dart';
import 'package:envelope_app/android_relay_ha_store.dart';
import 'package:envelope_app/envelope_native.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

void main() {
  final dll = Platform.environment['ENVELOPE_HA_FFI_LIBRARY'];
  final native = dll == null
      ? EnvelopeNative.load(Directory('../..').absolute)
      : EnvelopeNative.fromLibrary(DynamicLibrary.open(dll));
  sqfliteFfiInit();

  for (final scenario in [
    'delivered',
    'rejected',
    'deferred',
    'dropped',
    'transport ack',
    'other result',
    'wrong signer',
    'wrong device',
    'wrong ticket',
    'wrong version',
    'expired ticket',
    'tamper',
    'no route',
    'revoked at lookup',
    'revoked at ack',
    'sender revoked',
    'rate limited',
    'wrong generation',
    'other cluster',
    'terminal during lookup',
    'bad address',
    'offline both',
    'unconfirmed publication',
  ]) {
    test('device route $scenario', () async {
      final folder = await Directory.systemTemp.createTemp('md-route-');
      final db = AndroidDbStore.forTesting(
        databaseFactory: databaseFactoryFfi,
        databaseDirectory: folder.path,
      );
      await db.init('unit-test');
      addTearDown(() async {
        await db.close();
        await folder.delete(recursive: true);
      });
      final directory = <String, Map<String, Object?>>{};
      late AndroidMultiDevice alice, bob;
      late String ticket;
      late Map<String, Object?> endpoint, original;
      int clock() => DateTime.now().millisecondsSinceEpoch;
      void revoke(AndroidMultiDevice owner) {
        final state = owner.state;
        final revoked = owner.command('create_roster', {
          'root_identity_json': state.rootIdentityJson,
          'roster_version': 2,
          'devices': [],
          'revoked_device_ids': [state.deviceId],
          'roster_expires_at_unix_ms':
              clock() + const Duration(days: 364).inMilliseconds,
        });
        directory[state.accountKeyId] = {
          'roster': revoked['roster'],
          'object_version': '2',
        };
      }

      String receipt() {
        return jsonEncode(
          native.haV2({
            'op': 'sign_result',
            'identity_json': bob.state.deviceIdentityJson,
            'result': {
              'version': 2,
              for (final k in [
                'sender_key_id',
                'recipient_key_id',
                'envelope_id',
                'envelope_sha256',
              ])
                k: original[k],
              if (scenario == 'other result') 'envelope_id': 'different',
              'outcome': const ['deferred', 'rejected'].contains(scenario)
                  ? scenario
                  : 'delivered',
              'reason_code': const ['deferred', 'rejected'].contains(scenario)
                  ? 'NO_PERMISSION'
                  : '',
              'received_at': '${clock()}',
              'result_id': 'receipt-id',
              'result_sequence': '1',
              'signature': '',
            },
          }),
        );
      }

      int lookups = 0, ownLookups = 0, registrations = 0;
      Future<Map<String, Object?>> request(
        String path,
        String kind,
        Map<String, Object?> body,
        String identity,
        String actor,
        String method, {
        String? operationId,
      }) async {
        if (kind == 'publish_device_roster') {
          final roster = multiDeviceMap(body['roster']);
          final root =
              multiDeviceMap(roster['root_contact'])['key_id'] as String;
          return directory[root] = {'object_version': '1', 'roster': roster};
        }
        if (kind == 'lookup_device_roster') {
          final byAccount = directory[body['owner_key_id']];
          if (byAccount != null) return byAccount;
          if (body['device_key_id'] != null) {
            for (final entry in directory.values) {
              if ((multiDeviceMap(entry['roster'])['devices'] as List).any(
                (item) =>
                    multiDeviceMap(
                      multiDeviceMap(item)['device_contact'],
                    )['key_id'] ==
                    body['device_key_id'],
              )) {
                return entry;
              }
            }
          }
          throw RelayHaException(
            'AUTH_FAILED',
            reasonCode: body['device_key_id'] == null
                ? 'NOT_REGISTERED'
                : 'UNKNOWN_DEVICE',
          );
        }
        if (kind == 'register_route') {
          expect(path, 'v2/devices/register');
          expect(method, 'PUT');
          expect(actor, bob.state.deviceKeyId);
          expect(identity, bob.state.deviceIdentityJson);
          expect(body['expected_version'], '3');
          expect(
            body['owner_contact'],
            bob.state.certificate!['device_contact'],
          );
          endpoint = multiDeviceMap(body['endpoint']);
          registrations++;
          return {'ok': true};
        }
        if (kind == 'lookup_route' && actor == bob.state.deviceKeyId) {
          expect(body, {
            'owner_key_id': bob.state.deviceKeyId,
            'device_id': bob.state.deviceId,
          });
          ownLookups++;
          return {
            'endpoint':
                registrations == 0 || scenario == 'unconfirmed publication'
                ? null
                : endpoint,
            'object_version': registrations == 0 ? '3' : '4',
          };
        }
        expect(kind, 'lookup_route');
        expect(path, 'v2/routes/lookup');
        expect(method, 'POST');
        expect(actor, alice.state.deviceKeyId);
        expect(identity, alice.state.deviceIdentityJson);
        expect(body, {
          'owner_key_id': bob.state.deviceKeyId,
          'device_id': bob.state.deviceId,
        });
        lookups++;
        if (scenario == 'revoked at lookup') revoke(bob);
        if (scenario == 'terminal during lookup') {
          await db.relayHa.applyRecipientResult(
            receipt(),
            verify: (raw) async => native.haV2({
              'op': 'verify_result',
              'contact': bob.state.certificate!['device_contact'],
              'result': jsonDecode(raw),
              'binding': {
                for (final k in [
                  'operation_id',
                  'sender_key_id',
                  'recipient_key_id',
                  'envelope_id',
                  'envelope_sha256',
                ])
                  k: original[k],
                'not_after': '${original['not_after']}',
              },
            }),
          );
        }
        if (scenario == 'rate limited') {
          throw const RelayHaException('RATE_LIMITED');
        }
        return {
          'endpoint': scenario == 'no route' ? null : endpoint,
          'object_version': '1',
        };
      }

      Future<AndroidMultiDevice> primary(String name) async {
        final root = native.recoverIdentity(
          displayName: name,
          recoveryPhrase: native.generateRecoveryPhrase(),
        );
        final state = AndroidMultiDevice.generate(
          native: native.multiDevice,
          displayName: name,
          rootIdentityJson: root.identityJson,
          now: clock(),
        );
        final client = AndroidMultiDevice(
          state: state,
          native: native.multiDevice,
          request: request,
          save: (_) async {},
        );
        await client.initializePrimary();
        return client;
      }

      alice = await primary('Alice');
      bob = await primary('Bob');
      final a = alice.state, b = bob.state;
      final accounts = [a.accountKeyId, b.accountKeyId]..sort();
      final event = <String, Object?>{
        'version': 1,
        'logical_message_id': multiDeviceId(),
        'conversation_id': 'account:${accounts.join(':')}',
        'sender_account_id': a.accountKeyId,
        'recipient_account_id': b.accountKeyId,
        'sender_device_id': a.deviceId,
        'sender_device_generation': 1,
        'event_kind': 'chat_text',
        'created_at_unix_ms': clock(),
        'payload': {
          'text': 'private',
          'peer_account_contact': b.accountContact,
        },
      };
      final sealed = (await alice.sealFanout(
        peer: b.accountContact,
        event: event,
        reserveCounter: () async => 1,
      )).single;
      final sent = clock();
      final child = RelayOutgoingEnvelope(
        clusterId: 'isolated',
        senderKeyId: a.deviceKeyId,
        recipientKeyId: b.deviceKeyId,
        envelopeId: sealed['envelope_id'] as String,
        operationId: 'send-${sealed['envelope_id']}',
        logicalMessageId: '${a.accountKeyId}:${event['logical_message_id']}',
        envelopeBase64: sealed['envelope_b64'] as String,
        createdAt: sent,
        notAfter: sent + 60000,
      );
      await db.stageMultiDeviceOutgoing(
        message: null,
        event: event,
        envelopes: [child],
        recipients: {
          b.deviceKeyId: (
            account: b.accountKeyId,
            contact: jsonEncode(b.certificate!['device_contact']),
            binding: scenario == 'wrong generation'
                ? multiDeviceBinding({...b.certificate!, 'generation': 2})
                : sealed['local_recipient_binding'] as String,
          ),
        },
      );
      original = (await db.relayHa.pendingOutgoing()).single;

      if (scenario == 'sender revoked') revoke(alice);
      ticket = AndroidP2pTicket(
        deviceId: scenario == 'wrong ticket' ? a.deviceId : b.deviceId,
        addrs: [scenario == 'bad address' ? 'example.org' : '192.168.0.2'],
        port: 32124,
        createdAtUnixMs: sent - 100,
        expiresAtUnixMs: scenario == 'expired ticket' ? sent - 1 : sent + 30000,
      ).encode();
      endpoint = multiDeviceMap(
        jsonDecode(
          native
              .createDeviceEndpointUpdate(
                identityJson: scenario == 'wrong signer'
                    ? a.deviceIdentityJson
                    : b.deviceIdentityJson,
                deviceId: scenario == 'wrong device' ? a.deviceId : b.deviceId,
                p2pTicket: ticket,
                sessionId: multiDeviceId(),
                deviceListVersion: scenario == 'wrong version' ? 2 : 1,
              )
              .endpointJson,
        ),
      );
      if (scenario == 'tamper') endpoint['session_id'] = 'changed';
      final inbox = AndroidDbStore.forTesting(
        databaseFactory: databaseFactoryFfi,
        databaseDirectory: (await Directory(
          '${folder.path}/inbox',
        ).create()).path,
      );
      await inbox.init('inbox');
      addTearDown(inbox.close);
      if (scenario == 'delivered' || scenario == 'unconfirmed publication') {
        final publisher = AndroidMultiDeviceRoutes(
          client: bob,
          db: inbox,
          native: native,
          clusterId: 'isolated',
          isCurrent: () => true,
          direct: (_, _) => throw StateError('no direct send'),
          submit: (_) => throw StateError('no relay'),
        );
        if (scenario == 'unconfirmed publication') {
          await expectLater(publisher.register(ticket), throwsFormatException);
          expect(registrations, 1);
          return;
        }
        await publisher.register(ticket);
        expect(ownLookups, 2);
        expect(registrations, 1);
      }
      int direct = 0, relay = 0;
      Future<bool> receive(Map<String, Object?> row) async {
        final opened = await bob.open(
          senderDeviceKeyId: a.deviceKeyId,
          envelopeBase64: row['envelope_b64'] as String,
          expectedEnvelopeId: row['envelope_id'] as String,
          contacts: [a.accountContact],
        );
        expect(opened['event'], event);
        validateMultiDeviceApplicationEvent(
          multiDeviceMap(opened['event']),
          b.accountKeyId,
        );
        return inbox.commitMultiDeviceIncoming(
          opened: opened,
          envelopeBase64: row['envelope_b64'] as String,
          message: AndroidMessageRecord(
            envelopeId: child.logicalMessageId,
            conversationId: event['conversation_id'] as String,
            direction: 'incoming',
            peerKeyId: a.accountKeyId,
            peerDisplayName: 'Alice',
            createdAtUnixMs: event['created_at_unix_ms'] as int,
            messageCounter: opened['message_counter'] as int,
            text: 'private',
            opaqueEnvelopeBase64: '',
            isRead: false,
          ),
        );
      }

      final route = AndroidMultiDeviceRoutes(
        client: alice,
        db: db,
        native: native,
        clusterId: scenario == 'other cluster' ? 'another' : 'isolated',
        isCurrent: () => true,
        direct: (actual, row) async {
          direct++;
          expect(actual, ticket);
          expect(row, original);
          if (!const [
            'offline both',
            'rejected',
            'deferred',
          ].contains(scenario)) {
            expect(await receive(row), isTrue);
          }
          if (scenario == 'dropped' || scenario == 'offline both') {
            throw TimeoutException('ack');
          }
          if (scenario == 'transport ack') return '{"ok":true}';
          if (scenario == 'revoked at ack') {
            revoke(bob);
            return null;
          }
          if (scenario == 'delivered') {
            final descriptor = (await inbox.relayHa.pendingResults()).single;
            return jsonEncode(
              native.haV2({
                'op': 'sign_result',
                'identity_json': b.deviceIdentityJson,
                'result': {
                  ...multiDeviceMap(
                    jsonDecode(descriptor['descriptor_json'] as String),
                  ),
                  'signature': '',
                },
              }),
            );
          }
          return receipt();
        },
        submit: (row) async {
          relay++;
          expect(row, original);
          if (scenario == 'dropped') {
            await inbox.close();
            await inbox.init('inbox');
            expect(await receive(row), isFalse);
            expect(
              (await inbox.getMessage(child.logicalMessageId))?.text,
              'private',
            );
            expect(await inbox.relayHa.pendingResults(), hasLength(1));
          }
          if (scenario == 'offline both') {
            throw const RelayHaException('TRANSPORT_ERROR');
          }
        },
      );
      final skip = const [
        'revoked at lookup',
        'revoked at ack',
        'sender revoked',
        'wrong generation',
        'terminal during lookup',
      ].contains(scenario);
      if (scenario == 'rate limited' || scenario == 'offline both') {
        await expectLater(
          route.send(original),
          throwsA(isA<RelayHaException>()),
        );
      } else if (scenario == 'other cluster') {
        await expectLater(route.send(original), throwsStateError);
      } else {
        final result = await route.send(original);
        expect(
          result,
          scenario == 'rejected'
              ? DeviceRouteOutcome.signedRejection
              : scenario == 'deferred'
              ? DeviceRouteOutcome.signedDeferral
              : skip
              ? DeviceRouteOutcome.skipped
              : scenario == 'delivered'
              ? DeviceRouteOutcome.signedDelivery
              : DeviceRouteOutcome.mailboxSubmitted,
        );
      }
      expect(
        lookups,
        const [
              'sender revoked',
              'wrong generation',
              'other cluster',
            ].contains(scenario)
            ? 0
            : 1,
      );
      expect(
        direct,
        const [
              'delivered',
              'rejected',
              'deferred',
              'dropped',
              'other result',
              'revoked at ack',
              'transport ack',
              'offline both',
            ].contains(scenario)
            ? 1
            : 0,
      );
      expect(
        relay,
        skip ||
                const [
                  'delivered',
                  'rejected',
                  'deferred',
                  'other cluster',
                  'rate limited',
                ].contains(scenario)
            ? 0
            : 1,
      );
      await db.close();
      await db.init('unit-test');
      final after = (await db.relayHa.freshOutgoing(original))!.row;
      if (const ['rejected', 'deferred'].contains(scenario)) {
        expect(after['delivery_state'], scenario);
        if (scenario == 'deferred') {
          expect((await db.relayHa.outgoingRetry(after))?['attempt'], 1);
        }
      } else if (scenario == 'delivered' ||
          scenario == 'terminal during lookup') {
        expect(after['delivery_state'], 'delivered');
        expect(await route.send(original), DeviceRouteOutcome.skipped);
        expect(lookups, 1);
      } else {
        expect(after, original);
      }
    }, timeout: const Timeout(Duration(seconds: 60)));
  }
}
