import 'dart:convert';
import 'dart:ffi';
import 'dart:io';

import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/android_db_store.dart';
import 'package:envelope_app/android_multi_device.dart';
import 'package:envelope_app/android_account_recovery.dart';
import 'package:envelope_app/android_relay_ha_client.dart';
import 'package:envelope_app/android_relay_ha_store.dart';
import 'package:envelope_app/envelope_native.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

import 'tcp_read_interop.dart';

void main() {
  final library = Platform.environment['ENVELOPE_HA_FFI_LIBRARY'];
  final native = library == null
      ? EnvelopeNative.load(Directory('../..').absolute)
      : EnvelopeNative.fromLibrary(DynamicLibrary.open(library));
  final now = DateTime.now().millisecondsSinceEpoch;
  late Map<String, Map<String, Object?>> directory;
  late Map<String, Map<String, Object?>> operations;
  late List<String> publishOperations;
  bool loseNextPublishResponse = false;
  bool failNextFinalSave = false;
  bool failDeviceLookup = false;
  bool failOwnerLookup = false;
  int lookupCount = 0;
  String? savedState;
  Future<Map<String, Object?>> request(
    String path,
    String kind,
    Map<String, Object?> body,
    String identityJson,
    String actorId,
    String method, {
    String? operationId,
  }) async {
    if (kind == 'publish_device_roster') {
      publishOperations.add(operationId!);
      final cached = operations[operationId];
      if (cached != null) return cached;
      final roster = multiDeviceMap(body['roster']);
      final root = multiDeviceMap(roster['root_contact'])['key_id'] as String;
      final previous = directory[root];
      if (body['expected_version'] != (previous?['object_version'] ?? '0')) {
        throw const RelayHaException('OBJECT_VERSION_CONFLICT');
      }
      final response = {
        'roster': roster,
        'object_version':
            '${int.parse(previous?['object_version'] as String? ?? '0') + 1}',
      };
      directory[root] = response;
      operations[operationId] = response;
      if (loseNextPublishResponse) {
        loseNextPublishResponse = false;
        throw const RelayHaException('TRANSPORT_ERROR');
      }
      return response;
    }
    if (kind == 'lookup_device_roster') {
      lookupCount++;
      if ((body['device_key_id'] != null && failDeviceLookup) ||
          (body['owner_key_id'] != null && failOwnerLookup)) {
        throw const RelayHaException('TRANSPORT_ERROR', detail: 'HTTP 503');
      }
      if (body['owner_key_id'] != null) {
        final value = directory[body['owner_key_id']];
        if (value != null) return value;
      } else {
        for (final value in directory.values) {
          if ((multiDeviceMap(value['roster'])['devices'] as List).any(
            (raw) =>
                multiDeviceMap(
                  multiDeviceMap(raw)['device_contact'],
                )['key_id'] ==
                body['device_key_id'],
          )) {
            return value;
          }
        }
      }
      throw RelayHaException(
        'AUTH_FAILED',
        reasonCode: body['device_key_id'] != null
            ? 'UNKNOWN_DEVICE'
            : 'NOT_REGISTERED',
      );
    }
    throw StateError('Unexpected request $kind');
  }

  AndroidMultiDevice service(AndroidMultiDeviceState state) =>
      AndroidMultiDevice(
        state: state,
        native: native.multiDevice,
        request: request,
        clock: () => now,
        save: (value) async {
          if (failNextFinalSave && value.pendingPublishOperationId == null) {
            failNextFinalSave = false;
            throw StateError('simulated secure write failure');
          }
          savedState = value.toJson();
        },
      );
  Future<AndroidMultiDeviceState> primary(String name) async {
    final root = native.recoverIdentity(
      displayName: name,
      recoveryPhrase: native.generateRecoveryPhrase(),
    );
    final state = AndroidMultiDevice.generate(
      native: native.multiDevice,
      displayName: 'Android $name',
      rootIdentityJson: root.identityJson,
      now: now,
    );
    await service(state).initializePrimary();
    return state;
  }

  Map<String, Object?> chat(
    AndroidMultiDeviceState sender,
    AndroidMultiDeviceState recipient,
    String id,
  ) {
    final accounts = [sender.accountKeyId, recipient.accountKeyId]..sort();
    return {
      'version': 1,
      'logical_message_id': id,
      'conversation_id': 'account:${accounts.join(':')}',
      'sender_account_id': sender.accountKeyId,
      'recipient_account_id': recipient.accountKeyId,
      'sender_device_id': sender.deviceId,
      'sender_device_generation': 1,
      'event_kind': 'chat_text',
      'created_at_unix_ms': now,
      'payload': {
        'text': 'hello',
        'peer_account_contact': recipient.accountContact,
      },
    };
  }

  setUp(() {
    directory = {};
    operations = {};
    publishOperations = [];
    loseNextPublishResponse = false;
    failNextFinalSave = false;
    failDeviceLookup = false;
    failOwnerLookup = false;
    lookupCount = 0;
    savedState = null;
  });

  final bridge = Platform.environment['ENVELOPE_READ_INTEROP'];
  if (bridge != null) {
    test('paired Windows encrypted read interop', () async {
      final root = Directory(bridge);
      expect(root.absolute.path, bridge);
      expect(root.uri.pathSegments.where((s) => s.isNotEmpty).last,
          startsWith('read-interop-'));
      Future<void> publish(String name, Map<String, Object?> row) async {
        final path = '$bridge/$name';
        final draft = File('$path.tmp');
        await draft.writeAsString(jsonEncode(row), flush: true);
        await draft.rename(path);
      }

      Future<Map<String, Object?>> receive(String name) async {
        final file = File('$bridge/$name');
        for (var i = 0; i < 400; i++) {
          if (await file.exists()) {
            return multiDeviceMap(jsonDecode(await file.readAsString()));
          }
          await Future<void>.delayed(const Duration(milliseconds: 50));
        }
        throw StateError('Missing test host response $name');
      }

      final state = AndroidMultiDevice.generate(
        native: native.multiDevice, displayName: 'Android',
      );
      await publish('request.json', state.pairingRequest);
      final packet = await receive('approval.json');
      final approval = multiDeviceMap(packet['approval']);
      for (final key in ['own', 'peer']) {
        final entry = multiDeviceMap(packet[key]);
        final roster = multiDeviceMap(entry['roster']);
        final contact = multiDeviceMap(roster['root_contact']);
        directory[contact['key_id'] as String] = entry;
      }
      final client = AndroidMultiDevice(
        state: state, native: native.multiDevice, request: request,
        save: (value) async { savedState = value.toJson(); },
      );
      await client.complete(approval, native.parseContact);
      expect(state.rootIdentityJson, isNull);
      final windows = approval['contacts_sender_key_id'] as String;
      final snapshot = await client.open(
        senderDeviceKeyId: windows,
        envelopeBase64: approval['contacts_envelope_b64'] as String,
      );
      final contacts = multiDeviceMap(multiDeviceMap(snapshot['event'])['payload'])['contacts'] as List;
      final peer = multiDeviceMap(multiDeviceMap(contacts.single)['contact']);
      final peerId = peer['key_id'] as String;
      sqfliteFfiInit();
      final db = AndroidDbStore.forTesting(
        databaseFactory: databaseFactoryFfi, databaseDirectory: root.path,
      );
      await db.init('interop-ephemeral');
      addTearDown(db.close);
      final rows = (packet['messages'] as List).map(multiDeviceMap).toList();
      expect(rows, hasLength(3));
      Future<String> importChat(int index) async {
        final row = rows[index];
        final body = row['body'] as String;
        final opened = await client.open(
          senderDeviceKeyId: packet['peer_key'] as String,
          expectedEnvelopeId: row['id'] as String,
          envelopeBase64: body, contacts: [peer],
        );
        final event = multiDeviceMap(opened['event']);
        validateMultiDeviceApplicationEvent(event, state.accountKeyId);
        final text = multiDeviceMap(event['payload'])['text'] as String;
        expect(text, 'interop-$index');
        final id = '$peerId:${event['logical_message_id']}';
        final stored = await db.commitMultiDeviceIncoming(
          opened: opened, envelopeBase64: body,
          message: AndroidMessageRecord(
            envelopeId: id, conversationId: event['conversation_id'] as String,
            direction: 'incoming', peerKeyId: peerId, peerDisplayName: 'Peer',
            createdAtUnixMs: event['created_at_unix_ms'] as int,
            messageCounter: opened['message_counter'] as int, text: text,
            opaqueEnvelopeBase64: '', isRead: false,
          ),
        );
        expect(stored, isTrue);
        return id;
      }

      final first = await importChat(0);
      expect(await db.markIncomingMessagesRead(
          peerKeyId: peerId, localAccountId: state.accountKeyId), 1);
      await db.close();
      await db.init('interop-ephemeral');
      final pending = await db.pendingReadIds();
      expect(pending, [first]);
      final own = await client.lookup(state.accountContact);
      final target = (own['devices'] as List).map(multiDeviceMap).singleWhere(
        (c) => multiDeviceMap(c['device_contact'])['key_id'] == windows,
      );
      Future<Map<String, Object?>> seal(Map<String, Object?> event) async => client.command('seal', {
        'device_identity_json': state.deviceIdentityJson,
        'sender_certificate': state.certificate, 'sender_roster': own,
        'recipient_certificate': target, 'recipient_roster': own,
        'event': event,
        'message_counter': await db.reserveMessageCounter(),
      });
      final outbound = client.readSyncEvent(pending);
      final signed = await seal(outbound);
      final withheld = await seal(client.readSyncEvent(pending));
      final created = outbound['created_at_unix_ms'] as int;
      expect(signed['recipient_key_id'], windows);
      await db.stageMultiDeviceOutgoing(
        message: null,
        event: outbound,
        recipients: {
          windows: (
            account: state.accountKeyId,
            contact: jsonEncode(target['device_contact']),
            binding: multiDeviceBinding(target),
          ),
        },
        envelopes: [
          RelayOutgoingEnvelope(
            clusterId: 'interop',
            senderKeyId: state.deviceKeyId,
            recipientKeyId: windows,
            envelopeId: signed['envelope_id'] as String,
            operationId: 'send-${signed['envelope_id']}',
            logicalMessageId: '${state.accountKeyId}:${outbound['logical_message_id']}',
            envelopeBase64: signed['envelope_b64'] as String,
            createdAt: created,
            notAfter: created + const Duration(days: 7).inMilliseconds,
          ),
        ],
      );
      await db.close();
      await db.init('interop-ephemeral');
      expect(await db.pendingReadIds(), isEmpty);
      final queued = (await db.relayHa.pendingOutgoing()).single;
      expect(queued['envelope_id'], signed['envelope_id']);
      expect(queued['envelope_b64'] == signed['envelope_b64'], isTrue);
      await publish('read.json', {
        'id': queued['envelope_id'], 'ciphertext': queued['envelope_b64'],
        'observation': readSyncObservation(
          'read_sent', queued['envelope_id'] as String, outbound,
        ),
        'withheld': withheld['envelope_b64'],
      });
      final second = await importChat(1);
      final response = await receive('return.json');
      final body = response['body'] as String;
      final opened = await client.open(
        senderDeviceKeyId: windows, expectedEnvelopeId: response['id'] as String,
        envelopeBase64: body,
      );
      final event = multiDeviceMap(opened['event']);
      validateMultiDeviceApplicationEvent(event, state.accountKeyId);
      expect(event['event_kind'], 'read_sync');
      final ids = multiDeviceReadIds(event, state.accountKeyId);
      expect(ids, hasLength(2));
      expect(ids, contains(second));
      Future<bool> commit() => db.commitMultiDeviceIncoming(
        opened: opened, envelopeBase64: body,
      );
      expect(await commit(), isTrue);
      expect(await commit(), isFalse);
      await db.close();
      await db.init('interop-ephemeral');
      expect(ids, contains(await importChat(2)));
      final outgoingTrace = multiDeviceMap(response['observation']);
      expect(outgoingTrace['type'], 'read_sent');
      expect(readSyncObservation('read_applied', opened['envelope_id'] as String, event),
          {...outgoingTrace, 'type': 'read_applied'});
      final saved = await db.getMessages();
      expect(saved, hasLength(3));
      expect(saved.every((m) => m.isRead), isTrue);
      expect(await db.pendingReadIds(), isEmpty);
      await publish('done.json', {'id': opened['envelope_id']});
      if (Platform.environment['ENVELOPE_TCP_INTEROP'] == bridge) {
        await tcpInterop(client, native, db, peer,
            multiDeviceMap(multiDeviceMap(packet['peer'])['roster']),
            target, publish, receive);
      }
    }, timeout: const Timeout(Duration(seconds: 70)));
  }

  test('only the next inbox read overlaps and is consumed once', () async {
    final alice = await primary('Alice');
    final bob = await primary('Bob');
    final sealed = (await service(alice).sealFanout(
      peer: bob.accountContact,
      event: chat(alice, bob, 'pipeline'),
      reserveCounter: () async => 1,
    )).single;
    final row = {
      'envelope_id': sealed['envelope_id'],
      'envelope_b64': sealed['envelope_b64'],
      'sender_key_id': alice.deviceKeyId,
      'not_after': now + 60000,
    };
    final reader = service(bob);
    final overlaps = <(int?, bool)>[];
    Future<Map<String, Object?>> open({bool known = true}) => reader.open(
      senderDeviceKeyId: alice.deviceKeyId,
      expectedEnvelopeId: sealed['envelope_id'] as String,
      envelopeBase64: sealed['envelope_b64'] as String,
      contacts: [if (known) alice.accountContact],
      onInboxOverlap: (age, used) => overlaps.add((age, used)),
    );

    lookupCount = 0;
    reader.startNextInboxRead({...row, 'not_after': now});
    expect(lookupCount, 0);
    reader.startNextInboxRead(row);
    reader.startNextInboxRead(row);
    expect(lookupCount, 2);
    expect(bob.rosters, isNot(contains(alice.accountKeyId)));
    expect((await open())['envelope_id'], row['envelope_id']);
    expect(lookupCount, 2);
    await open();
    expect(lookupCount, 4);
    expect(overlaps.first.$1, inInclusiveRange(0, 40000));
    expect(overlaps.first.$2, isTrue);
    expect(overlaps.last, (null, false));

    reader.startNextInboxRead({...row, 'envelope_id': 'different'});
    await open();
    expect(lookupCount, 8);
    expect(overlaps.last.$1, isNotNull);
    expect(overlaps.last.$2, isFalse);
    reader.startNextInboxRead({...row, 'envelope_b64': 'different'});
    await open();
    expect(lookupCount, 12);
    reader.startNextInboxRead(row);
    await expectLater(
      open(known: false),
      throwsA(isA<AndroidMultiDeviceRejected>().having(
        (e) => e.reasonCode, 'reason', 'unknown_sender',
      )),
    );

    failDeviceLookup = true;
    reader.startNextInboxRead(row);
    await Future<void>.delayed(Duration.zero);
    await expectLater(open(), throwsA(isA<RelayHaException>()));
    failDeviceLookup = false;
    await open();

    reader.startNextInboxRead(row);
    bob.roster = {...bob.roster!};
    final previous = lookupCount;
    await open();
    expect(lookupCount, previous + 2);

    reader.startNextInboxRead(row);
    directory.remove(alice.accountKeyId);
    await Future<void>.delayed(const Duration(milliseconds: 55));
    await expectLater(
      open(),
      throwsA(isA<AndroidMultiDeviceRejected>().having(
        (e) => e.reasonCode, 'reason', 'unknown_sender_device',
      )),
    );
  });

  test('fresh unchanged inbox rosters are fully verified once per envelope', () async {
    final alice = await primary('Alice');
    final bob = await primary('Bob');
    final sealed = (await service(alice).sealFanout(
      peer: bob.accountContact,
      event: chat(alice, bob, 'verified-once'),
      reserveCounter: () async => 1,
    )).single;
    final calls = <String>[];
    var currentTime = now;
    var receiver = bob;
    Future<Map<String, Object?>> read({
      Map<String, Object?>? trusted,
      String? envelopeId,
      String? ciphertext,
    }) async {
      calls.clear();
      lookupCount = 0;
      final reader = AndroidMultiDevice(
        state: receiver,
        request: request,
        clock: () => currentTime,
        save: (state) async => savedState = state.toJson(),
        native: (input) {
          calls.add(input['op'] as String);
          return native.multiDevice(input);
        },
      );
      return reader.open(
        senderDeviceKeyId: alice.deviceKeyId,
        expectedEnvelopeId: envelopeId ?? sealed['envelope_id'] as String,
        envelopeBase64: ciphertext ?? sealed['envelope_b64'] as String,
        contacts: [trusted ?? alice.accountContact],
      );
    }

    await read();
    expect(calls, ['verify_roster', 'verify_roster', 'open']);
    final persisted = savedState!;
    receiver = AndroidMultiDeviceState.fromJson(persisted);
    for (var i = 0; i < 2; i++) {
      expect((await read())['envelope_id'], sealed['envelope_id']);
      expect(lookupCount, 2);
      expect(calls, ['open']);
    }
    await expectLater(
      read(envelopeId: 'wrong'),
      throwsA(isA<AndroidMultiDeviceRejected>().having(
        (e) => e.reasonCode, 'reason', 'envelope_id_mismatch',
      )),
    );
    await expectLater(
      read(ciphertext: 'AQID'),
      throwsA(isA<AndroidMultiDeviceRejected>().having(
        (e) => e.reasonCode, 'reason', 'ciphertext_rejected',
      )),
    );
    expect(calls, ['open', 'verify_roster', 'verify_roster', 'open']);
    currentTime = now + const Duration(days: 367).inMilliseconds;
    await expectLater(read(), throwsA(isA<EnvelopeNativeException>()));
    expect(calls, ['open', 'verify_roster']);
    currentTime = now;
    await expectLater(
      read(trusted: {
        ...alice.accountContact,
        'signing_public': bob.accountContact['signing_public'],
      }),
      throwsA(isA<EnvelopeNativeException>()),
    );
    expect(calls, ['verify_roster']);
    final old = receiver.rosters[alice.accountKeyId]!;
    old['roster_version'] = (old['roster_version'] as int) + 1;
    await expectLater(read(), throwsA(isA<EnvelopeNativeException>()));
    expect(calls, ['verify_roster']);
    receiver = AndroidMultiDeviceState.fromJson(persisted);
    receiver.rosters[alice.accountKeyId]!['signature'] = 'different';
    await expectLater(read(), throwsFormatException);
    expect(calls, ['verify_roster']);
    receiver = AndroidMultiDeviceState.fromJson(persisted);
    directory[bob.accountKeyId]!['object_version'] = 'changed';
    await read();
    expect(calls, ['verify_roster', 'verify_roster', 'open']);
    expect(receiver.publishedVersion, 'changed');
    directory.remove(alice.accountKeyId);
    await expectLater(
      read(),
      throwsA(isA<AndroidMultiDeviceRejected>().having(
        (e) => e.reasonCode, 'reason', 'unknown_sender_device',
      )),
    );
    expect(calls, isEmpty);
  });

  test('inbox retries unsaved watermarks and rejects revoked local devices', () async {
    final sender = await primary('Alice');
    final recipient = await primary('Bob');
    final sealed = (await service(sender).sealFanout(
      peer: recipient.accountContact,
      event: chat(sender, recipient, 'revoked'),
      reserveCounter: () async => 1,
    )).single;
    Future<Map<String, Object?>> receive(AndroidMultiDeviceState state) =>
        service(state).open(
          senderDeviceKeyId: sender.deviceKeyId,
          expectedEnvelopeId: sealed['envelope_id'] as String,
          envelopeBase64: sealed['envelope_b64'] as String,
          contacts: [sender.accountContact],
        );
    failNextFinalSave = true;
    await expectLater(
      service(recipient).lookup(sender.accountContact),
      throwsStateError,
    );
    savedState = null;
    await receive(recipient);
    final restored = AndroidMultiDeviceState.fromJson(savedState!);
    expect(restored.rosters, contains(sender.accountKeyId));

    // Even matching local and remote bytes cannot replace the native
    // signature check. A bad directory remains retryable.
    final good = directory[sender.accountKeyId]!;
    final changed = {...restored.rosters[sender.accountKeyId]!, 'signature': 'bad'};
    restored.rosters[sender.accountKeyId] = changed;
    directory[sender.accountKeyId] = {...good, 'roster': changed};
    await expectLater(receive(restored), throwsA(isA<EnvelopeNativeException>()));
    directory[sender.accountKeyId] = good;
    final revoked = service(recipient).command('create_roster', {
      'root_identity_json': recipient.rootIdentityJson,
      'roster_version': 2,
      'devices': [],
      'revoked_device_ids': [recipient.deviceId],
      'roster_expires_at_unix_ms':
          now + const Duration(days: 364).inMilliseconds,
    });
    directory[recipient.accountKeyId] = {
      'object_version': '2',
      'roster': revoked['roster'],
    };
    await expectLater(
      receive(recipient),
      throwsA(isA<AndroidMultiDeviceRejected>()),
    );
    expect(recipient.publishedRosterVersion, 2);
    expect(recipient.roster!['revoked_device_ids'], [recipient.deviceId]);
  });

  test('real shared C ABI authorizes linked device, encrypted snapshot, peer delivery and own outgoing mirror', () async {
    final alice = await primary('Alice');
    final bob = await primary('Bob');
    final windows = AndroidMultiDevice.generate(
      native: native.multiDevice,
      displayName: 'Windows Alice',
      now: now,
    );
    final approval = await service(alice).approve(
      windows.pairingRequest,
      confirmedChallenge: windows.pairingRequest['challenge'] as String,
      snapshotCounter: 1,
      contacts: [
        {
          'contact': bob.accountContact,
          'remark': 'Bob work',
          'revision': 1,
          'author_device_id': alice.deviceId,
          'deleted': false,
        },
      ],
    );
    expect(jsonEncode(approval), isNot(contains('signing_secret')));
    expect(approval.containsKey('contacts'), false);
    await service(windows).complete(approval, native.parseContact);
    expect(windows.rootIdentityJson, isNull);
    expect(windows.deviceKeyId, isNot(alice.deviceKeyId));
    expect(windows.accountKeyId, alice.accountKeyId);
    final snapshot = await service(windows).open(
      senderDeviceKeyId: alice.deviceKeyId,
      envelopeBase64: approval['contacts_envelope_b64'] as String,
      contacts: [],
    );
    expect(multiDeviceMap(snapshot['event'])['event_kind'], 'contact_sync');
    validateMultiDeviceApplicationEvent(
      multiDeviceMap(snapshot['event']),
      alice.accountKeyId,
      authorizedContactAuthors: {alice.deviceId, windows.deviceId},
    );
    var counter = 10;
    final event = chat(windows, bob, 'logical-1');
    final fanout = await service(windows).sealFanout(
      peer: bob.accountContact,
      event: event,
      reserveCounter: () async => fail('batch reservation was requested'),
      reserveBatch: (count) async {
        expect(count, 2);
        return [for (var i = 0; i < count; i++) ++counter];
      },
    );
    expect(fanout.length, 2);
    final toBob = fanout.singleWhere(
      (row) => row['recipient_key_id'] == bob.deviceKeyId,
    );
    final toOwn = fanout.singleWhere(
      (row) => row['recipient_key_id'] == alice.deviceKeyId,
    );
    final beforePeer = lookupCount;
    final requestedRoots = <String>[];
    final received = await service(bob).open(
      senderDeviceKeyId: windows.deviceKeyId,
      envelopeBase64: toBob['envelope_b64'] as String,
      findContact: (id) async {
        requestedRoots.add(id);
        return alice.accountContact;
      },
      expectedEnvelopeId: toBob['envelope_id'] as String,
    );
    expect(requestedRoots, [alice.accountKeyId]);
    expect(lookupCount - beforePeer, 2);
    final beforeMirror = lookupCount;
    final mirror = await service(alice).open(
      senderDeviceKeyId: windows.deviceKeyId,
      envelopeBase64: toOwn['envelope_b64'] as String,
      findContact: (_) async => fail('Mirrors must use the local account root'),
      expectedEnvelopeId: toOwn['envelope_id'] as String,
    );
    expect(lookupCount - beforeMirror, 1);
    for (final wrong in [null, bob.accountContact]) {
      await expectLater(
        service(bob).open(
          senderDeviceKeyId: windows.deviceKeyId,
          envelopeBase64: toBob['envelope_b64'] as String,
          findContact: (_) async => wrong,
        ),
        throwsA(isA<AndroidMultiDeviceRejected>().having(
          (e) => e.reasonCode, 'reasonCode', 'unknown_sender',
        )),
      );
    }
    expect(received['message_counter'], 11);
    expect(mirror['message_counter'], 12);
    expect(
      multiDeviceCanonical(received['event']),
      multiDeviceCanonical(mirror['event']),
    );
    expect(
      multiDeviceMap(mirror['event'])['sender_account_id'],
      alice.accountKeyId,
    );
    await expectLater(
      service(bob).open(
        senderDeviceKeyId: windows.deviceKeyId,
        envelopeBase64: toBob['envelope_b64'] as String,
        contacts: [alice.accountContact],
        expectedEnvelopeId: 'wrong-outer-id',
      ),
      throwsA(
        isA<AndroidMultiDeviceRejected>().having(
          (e) => e.reasonCode,
          'reason',
          'envelope_id_mismatch',
        ),
      ),
    );
    await expectLater(
      service(bob).open(
        senderDeviceKeyId: windows.deviceKeyId,
        envelopeBase64: toBob['envelope_b64'] as String,
        contacts: [],
      ),
      throwsA(isA<AndroidMultiDeviceRejected>()),
    );
  });

  test(
    'approved public package cannot bind a different pending device',
    () async {
      final alice = await primary('Alice');
      final device = AndroidMultiDevice.generate(
        native: native.multiDevice,
        displayName: 'Windows',
        now: now,
      );
      final other = AndroidMultiDevice.generate(
        native: native.multiDevice,
        displayName: 'Other',
        now: now,
      );
      final approval = await service(alice).approve(
        device.pairingRequest,
        confirmedChallenge: device.pairingRequest['challenge'] as String,
        contacts: [],
        snapshotCounter: 1,
      );
      await expectLater(
        service(other).complete(approval, native.parseContact),
        throwsFormatException,
      );
      expect(other.isBound, false);
      await service(device).complete(approval, native.parseContact);
      expect(device.isBound, true);
      expect(device.rootIdentityJson, isNull);
      final pending = jsonEncode(other.pairingRequest);
      await expectLater(
        service(device).approve(
          other.pairingRequest,
          confirmedChallenge: other.pairingRequest['challenge'] as String,
          contacts: [],
          snapshotCounter: 2,
        ),
        throwsFormatException,
      );
      expect(jsonEncode(other.pairingRequest), pending);
      expect(other.isBound, false);
      expect(device.accountKeyId, alice.accountKeyId);
    },
  );

  test(
    'chat payload binds the contact to its recipient and rejects blank text',
    () async {
      final alice = await primary('Alice');
      final bob = await primary('Bob');
      final event = chat(alice, bob, 'valid');
      validateMultiDeviceApplicationEvent(event, bob.accountKeyId);
      for (final payload in [
        {'text': 'hello'},
        {'text': 'hello', 'peer_account_contact': alice.accountContact},
        {'text': '   ', 'peer_account_contact': bob.accountContact},
      ]) {
        expect(
          () => validateMultiDeviceApplicationEvent({
            ...event,
            'payload': payload,
          }, bob.accountKeyId),
          throwsA(isA<AndroidMultiDeviceRejected>()),
        );
      }
    },
  );

  test('retry checks fresh signed ownership and never redirects revoked ciphertext', () async {
    final alice = await primary('Alice');
    final bob = await primary('Bob');
    final sender = service(alice);
    final initial = await sender.lookup(bob.accountContact);
    final original = jsonEncode(multiDeviceMap(bob.certificate)['device_contact']);
    final pin = multiDeviceBinding(bob.certificate!);
    Future<bool> eligible({String? proof, String? binding}) => sender.retryTargetActive(
      deviceKeyId: bob.deviceKeyId,
      accountKeyId: bob.accountKeyId,
      contactJson: proof ?? original,
      binding: binding ?? pin,
    );
    expect(await eligible(), isTrue);
    expect(await eligible(binding: multiDeviceBinding({
      ...bob.certificate!, 'generation': 2,
    })), isFalse);
    expect(await eligible(binding: multiDeviceBinding({
      ...bob.certificate!, 'device_id': 'another',
    })), isFalse);
    final sealed = await sender.sealFanout(
      peer: bob.accountContact,
      event: chat(alice, bob, 'pin'),
      reserveCounter: () async => 1,
    );
    expect(sealed.single['local_recipient_binding'], pin);
    await expectLater(eligible(proof: '{"key_id":"other"}'), throwsFormatException);
    final forged = multiDeviceMap(jsonDecode(original));
    forged['signing_public'] = 'different';
    await expectLater(eligible(proof: jsonEncode(forged)), throwsFormatException);
    final next = AndroidMultiDevice.generate(
      native: native.multiDevice, displayName: 'Bob rebound', now: now,
    );
    final approval = await service(bob).approve(
      next.pairingRequest, confirmedChallenge: next.pairingRequest['challenge'] as String,
      snapshotCounter: 1, contacts: [],
    );
    final certificate = multiDeviceMap(approval['certificate']);
    final replacement = service(bob).command('create_roster', {
      'root_identity_json': bob.rootIdentityJson,
      'roster_version': 3,
      'devices': [certificate],
      'revoked_device_ids': [bob.deviceId],
      'roster_expires_at_unix_ms': now + const Duration(days: 364).inMilliseconds,
    });
    directory[bob.accountKeyId] = {
      'object_version': '3', 'roster': replacement['roster'],
    };
    expect(await eligible(), isFalse);
    expect(await sender.retryTargetActive(
      deviceKeyId: next.deviceKeyId, accountKeyId: bob.accountKeyId,
      contactJson: jsonEncode(certificate['device_contact']),
      binding: multiDeviceBinding(certificate),
    ), isTrue);
    directory[bob.accountKeyId] = {'object_version': '1', 'roster': initial};
    await expectLater(eligible(), throwsA(isA<EnvelopeNativeException>()));
    directory[bob.accountKeyId] = {
      'object_version': '3', 'roster': replacement['roster'],
    };
    final removedSender = sender.command('create_roster', {
      'root_identity_json': alice.rootIdentityJson,
      'roster_version': 2,
      'devices': [],
      'revoked_device_ids': [alice.deviceId],
      'roster_expires_at_unix_ms': now + const Duration(days: 364).inMilliseconds,
    });
    directory[alice.accountKeyId] = {
      'object_version': '2', 'roster': removedSender['roster'],
    };
    expect(await sender.retryTargetActive(
      deviceKeyId: next.deviceKeyId, accountKeyId: bob.accountKeyId,
      contactJson: jsonEncode(certificate['device_contact']),
      binding: multiDeviceBinding(certificate),
    ), isFalse);
  });

  test('own mirror cannot substitute for an empty peer roster', () async {
    final alice = await primary('Alice');
    final bob = await primary('Bob');
    final linked = AndroidMultiDevice.generate(
      native: native.multiDevice,
      displayName: 'Linked',
      rootIdentityJson: alice.rootIdentityJson,
      now: now,
    );
    await service(linked).initializePrimary();
    final empty = service(bob).command('create_roster', {
      'root_identity_json': bob.rootIdentityJson,
      'roster_version': 2,
      'devices': [],
      'revoked_device_ids': [bob.deviceId],
      'roster_expires_at_unix_ms':
          now + const Duration(days: 364).inMilliseconds,
    });
    directory[bob.accountKeyId] = {
      'object_version': '2',
      'roster': empty['roster'],
    };
    await expectLater(
      service(alice).sealFanout(
        peer: bob.accountContact,
        event: chat(alice, bob, 'peer-unavailable'),
        reserveCounter: () async => fail('No mirror should have been sealed'),
      ),
      throwsFormatException,
    );
  });

  test('binding checks the published watermark and the encrypted snapshot before saving', () async {
    final alice = await primary('Alice 🚀');
    final first = directory[alice.accountKeyId]!;
    final linked = AndroidMultiDevice.generate(
      native: native.multiDevice,
      displayName: '手机 📱',
      now: now,
    );
    final approval = await service(alice).approve(
      linked.pairingRequest,
      confirmedChallenge: linked.pairingRequest['challenge'] as String,
      contacts: [],
      snapshotCounter: 1,
    );
    expect(
      multiDeviceMap(approval['certificate'])['pairing_proof'],
      isA<Map>(),
    );
    final current = directory[alice.accountKeyId]!;
    directory[alice.accountKeyId] = first;
    final restored = AndroidMultiDeviceState.fromJson(savedState!);
    await expectLater(
      service(restored).lookup(restored.accountContact),
      throwsA(isA<EnvelopeNativeException>()),
    );
    final alternative = service(alice).command('create_roster', {
      'root_identity_json': alice.rootIdentityJson,
      'roster_version': 2,
      'devices': alice.roster!['devices'],
      'revoked_device_ids': ['conflicting-id'],
      'roster_expires_at_unix_ms':
          now + const Duration(days: 364).inMilliseconds,
    });
    directory[alice.accountKeyId] = {
      ...current,
      'roster': alternative['roster'],
    };
    await expectLater(
      service(linked).complete(approval, native.parseContact),
      throwsFormatException,
    );
    directory[alice.accountKeyId] = current;
    await expectLater(
      service(linked).complete({
        ...approval,
        'contacts_envelope_b64': null,
      }, native.parseContact),
      throwsFormatException,
    );
    final chatEnvelope = service(alice).command('seal', {
      'device_identity_json': alice.deviceIdentityJson,
      'sender_certificate': alice.certificate,
      'sender_roster': alice.roster,
      'recipient_certificate': approval['certificate'],
      'recipient_roster': alice.roster,
      'message_counter': 2,
      'event': chat(alice, alice, 'bad-snapshot'),
    });
    await expectLater(
      service(linked).complete({
        ...approval,
        'contacts_envelope_b64': chatEnvelope['envelope_b64'],
      }, native.parseContact),
      throwsFormatException,
    );
    expect(linked.isBound, isFalse);
    await service(linked).complete(approval, native.parseContact);
    await expectLater(
      service(alice).sealFanout(
        peer: alice.accountContact,
        event: chat(alice, alice, 'self'),
        reserveCounter: () async => fail('Cannot send to own contact'),
      ),
      throwsFormatException,
    );
  });

  test(
    'an interrupted first lookup resumes with the original primary certificate',
    () async {
      failOwnerLookup = true;
      await expectLater(primary('Alice'), throwsA(isA<RelayHaException>()));
      final restored = AndroidMultiDeviceState.fromJson(savedState!);
      final certificate = restored.certificate;
      expect(certificate, isNotNull);
      expect(restored.isPrimary, isTrue);
      expect(restored.isBound, isFalse);
      expect(publishOperations, isEmpty);
      failOwnerLookup = false;
      await service(restored).initializePrimary();
      expect(restored.isBound, isTrue);
      expect(restored.certificate, certificate);
      expect(restored.publishedRosterVersion, 1);
    },
  );

  test('invalid snapshot keys and failed secure writes preserve the pending link for retry', () async {
    final alice = await primary('Alice');
    final bob = await primary('Bob');
    final linked = AndroidMultiDevice.generate(
      native: native.multiDevice,
      displayName: 'Phone',
      now: now,
    );
    final requestBefore = linked.toJson();
    Future<Map<String, Object?>> approve(
      Map<String, Object?> contact,
      int counter,
    ) => service(alice).approve(
      linked.pairingRequest,
      confirmedChallenge: linked.pairingRequest['challenge'] as String,
      contacts: [
        {'contact': contact, 'revision': 1, 'author_device_id': alice.deviceId},
      ],
      snapshotCounter: counter,
    );
    final invalid = await approve({
      ...bob.accountContact,
      'key_id': linked.deviceKeyId,
    }, 1);
    await expectLater(
      service(linked).complete(invalid, native.parseContact),
      throwsA(isA<EnvelopeNativeException>()),
    );
    expect(linked.toJson(), requestBefore);
    final valid = await approve(bob.accountContact, 2);
    failNextFinalSave = true;
    await expectLater(
      service(linked).complete(valid, native.parseContact),
      throwsStateError,
    );
    expect(linked.toJson(), requestBefore);
    await service(linked).complete(valid, native.parseContact);
    expect(linked.isBound, isTrue);
    expect(linked.pendingApproval, valid);
    expect(savedState, linked.toJson());
  });

  test('recovery verifies an expired Unicode roster and rejects a future issue date', () async {
    final original = await primary('账户🌙');
    final later = now + const Duration(days: 367).inMilliseconds;
    final recovery = AndroidMultiDevice.generate(
      native: native.multiDevice,
      displayName: '恢复 📲',
      rootIdentityJson: original.rootIdentityJson,
      now: later,
    );
    await AndroidMultiDevice(
      state: recovery,
      native: native.multiDevice,
      request: request,
      clock: () => later,
      save: (_) async {},
    ).initializePrimary();
    expect(recovery.roster!['revoked_device_ids'], contains(original.deviceId));
    expect(recovery.roster!['devices'], hasLength(1));
    final stale = AndroidMultiDevice.generate(
      native: native.multiDevice,
      displayName: 'Old',
      rootIdentityJson: original.rootIdentityJson,
      now: now,
    );
    await expectLater(
      service(stale).initializePrimary(),
      throwsFormatException,
    );
  });

  test('lost publish response reuses persisted operation after restart; final save rollback preserves retry', () async {
    final root = native.recoverIdentity(
      displayName: 'Alice',
      recoveryPhrase: native.generateRecoveryPhrase(),
    );
    final state = AndroidMultiDevice.generate(
      native: native.multiDevice,
      displayName: 'Android',
      rootIdentityJson: root.identityJson,
      now: now,
    );
    loseNextPublishResponse = true;
    await expectLater(
      service(state).initializePrimary(),
      throwsA(isA<RelayHaException>()),
    );
    final restored = AndroidMultiDeviceState.fromJson(savedState!);
    final operation = restored.pendingPublishOperationId;
    failNextFinalSave = true;
    await expectLater(service(restored).publish(), throwsStateError);
    expect(restored.pendingPublishOperationId, operation);
    expect(restored.publishedVersion, '0');
    await service(restored).publish();
    expect(restored.pendingPublishOperationId, isNull);
    expect(restored.publishedVersion, '1');
    expect(publishOperations.toSet(), {operation});
    final count = publishOperations.length;
    await service(restored).publish();
    expect(publishOperations.length, count);
  });

  test(
    'lost approval response still yields a usable package on retry',
    () async {
      final alice = await primary('Alice');
      final linked = AndroidMultiDevice.generate(
        native: native.multiDevice,
        displayName: 'Linked',
        now: now,
      );
      Future<Map<String, Object?>> approve(AndroidMultiDeviceState manager) =>
          service(manager).approve(
            linked.pairingRequest,
            confirmedChallenge: linked.pairingRequest['challenge'] as String,
            contacts: [],
            snapshotCounter: 1,
          );
      loseNextPublishResponse = true;
      await expectLater(approve(alice), throwsA(isA<RelayHaException>()));
      final restarted = AndroidMultiDeviceState.fromJson(savedState!);
      final completion = await approve(restarted);
      await service(linked).complete(completion, native.parseContact);
      expect(linked.isBound, isTrue);
      expect(restarted.publishedRosterVersion, 2);
      expect(publishOperations.toSet(), hasLength(2));
    },
  );

  test(
    'losing a concurrent roster edit does not block all future lookups',
    () async {
      final alice = await primary('Alice');
      final other = AndroidMultiDevice.generate(
        native: native.multiDevice,
        displayName: 'New manager',
        now: now,
        rootIdentityJson: alice.rootIdentityJson,
      );
      await service(other).initializePrimary();
      alice.roster = multiDeviceMap(
        service(alice).command('create_roster', {
          'root_identity_json': alice.rootIdentityJson,
          'roster_version': 2,
          'devices': alice.roster!['devices'],
          'revoked_device_ids': ['concurrent-edit'],
          'roster_expires_at_unix_ms':
              now + const Duration(days: 364).inMilliseconds,
        })['roster'],
      );
      await expectLater(
        service(alice).publish(),
        throwsA(isA<RelayHaException>()),
      );
      final restored = AndroidMultiDeviceState.fromJson(savedState!);
      expect(restored.pendingPublishOperationId, isNull);
      final actual = await service(restored).lookup(restored.accountContact);
      expect(actual, other.roster);
      expect(actual['devices'], hasLength(2));
    },
  );

  test('root phrase recovery authorizes a fresh transport device on existing roster', () async {
    final original = await primary('Alice');
    final recovered = AndroidMultiDevice.generate(
      native: native.multiDevice,
      displayName: 'Recovered Android',
      rootIdentityJson: original.rootIdentityJson,
      now: now,
    );
    await service(recovered).initializePrimary();
    expect(recovered.accountKeyId, original.accountKeyId);
    expect(recovered.deviceKeyId, isNot(original.deviceKeyId));
    expect((recovered.roster!['devices'] as List).length, 2);
    expect(recovered.roster!['roster_version'], 2);
  });

  test('binding snapshot persists through restart and DB failure and decrypts locally without directory access', () async {
    final alice = await primary('Alice');
    final bob = await primary('Bob');
    final linked = AndroidMultiDevice.generate(
      native: native.multiDevice,
      displayName: 'Linked',
      now: now,
    );
    final approval = await service(alice).approve(
      linked.pairingRequest,
      confirmedChallenge: linked.pairingRequest['challenge'] as String,
      snapshotCounter: 1,
      contacts: [
        {
          'contact': bob.accountContact,
          'remark': 'Bob',
          'revision': 1,
          'author_device_id': alice.deviceId,
          'deleted': false,
        },
      ],
    );
    await service(linked).complete(approval, native.parseContact);
    final restored = AndroidMultiDeviceState.fromJson(savedState!);
    final before = lookupCount;
    await expectLater(
      service(restored).applyPendingSnapshot((opened, body) async {
        throw StateError('database unavailable');
      }),
      throwsStateError,
    );
    expect(restored.pendingApproval, isNotNull);
    Map<String, Object?>? applied;
    await service(restored).applyPendingSnapshot((opened, body) async {
      applied = opened;
    });
    expect(multiDeviceMap(applied!['event'])['event_kind'], 'contact_sync');
    expect(restored.pendingApproval, isNull);
    expect(lookupCount, before);
    expect(
      AndroidMultiDeviceState.fromJson(savedState!).pendingApproval,
      isNull,
    );
  });

  test('repeat fetch verifies the directory but saves only changed or previously failed watermarks', () async {
    final alice = await primary('Alice');
    final bob = await primary('Bob');
    final before = lookupCount;
    failNextFinalSave = true;
    await expectLater(service(alice).lookup(bob.accountContact), throwsStateError);
    savedState = null;
    await service(alice).lookup(bob.accountContact);
    expect(AndroidMultiDeviceState.fromJson(savedState!).rosters, contains(bob.accountKeyId));
    savedState = null;
    await service(alice).lookup(bob.accountContact);
    expect(savedState, isNull);
    expect(lookupCount - before, 3);
    final tampered = directory[bob.accountKeyId]!;
    tampered['roster'] = {...multiDeviceMap(tampered['roster']), 'signature': 'tampered'};
    await expectLater(service(alice).lookup(bob.accountContact), throwsA(isA<EnvelopeNativeException>()));
  });

  test('persisted signed roster watermark rejects rollback and equal-version conflicting signed roster', () async {
    final alice = await primary('Alice');
    final versionOne = directory[alice.accountKeyId]!;
    // Use a second transport device to advance the signed directory.
    final recovered = AndroidMultiDevice.generate(
      native: native.multiDevice,
      displayName: 'Recovered',
      rootIdentityJson: alice.rootIdentityJson,
      now: now,
    );
    await service(recovered).initializePrimary();
    await service(alice).lookup(alice.accountContact);
    final restored = AndroidMultiDeviceState.fromJson(savedState!);
    directory[alice.accountKeyId] = versionOne;
    await expectLater(
      service(restored).lookup(restored.accountContact),
      throwsA(isA<EnvelopeNativeException>()),
    );
    final current = restored.roster!;
    final alternative = service(alice).command('create_roster', {
      'root_identity_json': alice.rootIdentityJson,
      'roster_version': current['roster_version'],
      'devices': current['devices'],
      'revoked_device_ids': ['historical-other'],
      'roster_expires_at_unix_ms':
          now + const Duration(days: 364).inMilliseconds,
    });
    directory[alice.accountKeyId] = {
      'roster': alternative['roster'],
      'object_version': '99',
    };
    await expectLater(
      service(restored).lookup(restored.accountContact),
      throwsFormatException,
    );
  });

  test('only explicit unknown sender directory result is permanent; 503 remains retryable', () async {
    final alice = await primary('Alice');
    await expectLater(
      service(alice).open(
        senderDeviceKeyId: 'unknown-device',
        envelopeBase64: 'AQID',
        contacts: [],
      ),
      throwsA(
        isA<AndroidMultiDeviceRejected>().having(
          (e) => e.reasonCode,
          'reason',
          'unknown_sender_device',
        ),
      ),
    );
    failDeviceLookup = true;
    await expectLater(
      service(alice).open(
        senderDeviceKeyId: 'unknown-device',
        envelopeBase64: 'AQID',
        contacts: [],
      ),
      throwsA(isA<RelayHaException>()),
    );
  });
  test('recovery journal survives lost response without replacing active account; resume reuses device and operation', () async {
    final original = await primary('Alice');
    String? journal;
    AndroidMultiDeviceState? installed;
    var installs = 0;
    AndroidAccountRecovery recovery() => AndroidAccountRecovery(
      native: native.multiDevice,
      request: request,
      readJournal: () async => journal,
      writeJournal: (text) async => journal = text,
      clearJournal: () async => journal = null,
      install: (state) async {
        installed = state;
        installs++;
      },
    );
    loseNextPublishResponse = true;
    await expectLater(
      recovery().restore(rootIdentityJson: original.rootIdentityJson),
      throwsA(isA<RelayHaException>()),
    );
    expect(installed, isNull);
    final pending = AndroidMultiDeviceState.fromJson(
      multiDeviceMap(jsonDecode(journal!))['state'] as String,
    );
    final operation = pending.pendingPublishOperationId;
    final restored = await recovery().restore();
    expect(restored.deviceKeyId, pending.deviceKeyId);
    expect(restored.deviceKeyId, isNot(original.deviceKeyId));
    expect(restored.accountKeyId, original.accountKeyId);
    expect(publishOperations.where((id) => id == operation).length, 2);
    expect(
      (directory[original.accountKeyId]!['roster'] as Map)['devices'],
      hasLength(2),
    );
    expect(installs, 1);
    expect(journal, isNull);
  });

  test('recovery network failure preserves journal and does not install; another account cannot overwrite it', () async {
    final original = await primary('Alice');
    final foreign = await primary('Bob');
    String? journal;
    var offline = true;
    var installs = 0;
    final recovery = AndroidAccountRecovery(
      native: native.multiDevice,
      request: (path, kind, body, identity, actor, method, {operationId}) {
        if (offline) throw const RelayHaException('TRANSPORT_ERROR');
        return request(
          path,
          kind,
          body,
          identity,
          actor,
          method,
          operationId: operationId,
        );
      },
      readJournal: () async => journal,
      writeJournal: (text) async => journal = text,
      clearJournal: () async => journal = null,
      install: (_) async {
        installs++;
      },
    );
    await expectLater(
      recovery.restore(rootIdentityJson: original.rootIdentityJson),
      throwsA(isA<RelayHaException>()),
    );
    final pending = AndroidMultiDeviceState.fromJson(
      multiDeviceMap(jsonDecode(journal!))['state'] as String,
    );
    expect(installs, 0);
    expect(pending.certificate, isNotNull);
    await expectLater(
      recovery.restore(rootIdentityJson: foreign.rootIdentityJson),
      throwsStateError,
    );
    offline = false;
    final restored = await recovery.restore();
    expect(restored.deviceKeyId, pending.deviceKeyId);
    expect(installs, 1);
  });

  test('recovery resumes local installation without network or a second authorization', () async {
    final original = await primary('Alice');
    String? journal;
    var failInstall = true;
    var online = true;
    var installs = 0;
    final recovery = AndroidAccountRecovery(
      native: native.multiDevice,
      request: (path, kind, body, identity, actor, method, {operationId}) {
        if (!online) {
          throw StateError(
            'must not access server while finishing installation',
          );
        }
        return request(
          path,
          kind,
          body,
          identity,
          actor,
          method,
          operationId: operationId,
        );
      },
      readJournal: () async => journal,
      writeJournal: (text) async => journal = text,
      clearJournal: () async => journal = null,
      install: (_) async {
        installs++;
        if (failInstall) throw StateError('secure store unavailable');
      },
    );
    await expectLater(
      recovery.restore(rootIdentityJson: original.rootIdentityJson),
      throwsStateError,
    );
    expect(multiDeviceMap(jsonDecode(journal!))['phase'], 'installing');
    final published = publishOperations.length;
    failInstall = false;
    online = false;
    await recovery.restore();
    expect(installs, 2);
    expect(publishOperations.length, published);
    expect(journal, isNull);
  });

  test('recovery refuses to publish or install when its encrypted journal cannot be saved', () async {
    final original = await primary('Alice');
    var requests = 0;
    var installs = 0;
    final recovery = AndroidAccountRecovery(
      native: native.multiDevice,
      request: (path, kind, body, identity, actor, method, {operationId}) {
        requests++;
        return request(
          path,
          kind,
          body,
          identity,
          actor,
          method,
          operationId: operationId,
        );
      },
      readJournal: () async => null,
      writeJournal: (_) async => throw StateError('secure journal full'),
      clearJournal: () async {},
      install: (_) async {
        installs++;
      },
    );
    await expectLater(
      recovery.restore(rootIdentityJson: original.rootIdentityJson),
      throwsStateError,
    );
    expect(requests, 0);
    expect(installs, 0);
  });

  test(
    'recovery journal cleanup retry never reinstalls an installed account',
    () async {
      final original = await primary('Alice');
      String? journal;
      var failCleanup = true;
      var installs = 0;
      final recovery = AndroidAccountRecovery(
        native: native.multiDevice,
        request: request,
        readJournal: () async => journal,
        writeJournal: (text) async => journal = text,
        clearJournal: () async {
          if (failCleanup) throw StateError('journal cleanup interrupted');
          journal = null;
        },
        install: (_) async {
          installs++;
        },
      );
      await expectLater(
        recovery.restore(rootIdentityJson: original.rootIdentityJson),
        throwsStateError,
      );
      expect(multiDeviceMap(jsonDecode(journal!))['phase'], 'installed');
      final published = publishOperations.length;
      failCleanup = false;
      await recovery.restore();
      expect(installs, 1);
      expect(publishOperations.length, published);
      expect(journal, isNull);
    },
  );

  test(
    'recovery handles concurrent roster update by rebasing the same device',
    () async {
      final original = await primary('Alice');
      String? journal;
      var conflict = true;
      final recovery = AndroidAccountRecovery(
        native: native.multiDevice,
        request: request,
        readJournal: () async => journal,
        writeJournal: (text) async {
          journal = text;
          final candidate = AndroidMultiDeviceState.fromJson(
            multiDeviceMap(jsonDecode(text))['state'] as String,
          );
          if (conflict &&
              candidate.isBound &&
              candidate.pendingPublishOperationId != null) {
            conflict = false;
            final roster = native.multiDevice({
              'op': 'create_roster',
              'root_identity_json': original.rootIdentityJson,
              'roster_version': 2,
              'devices': original.roster!['devices'],
              'revoked_device_ids': [],
              'now_unix_ms': now,
              'roster_expires_at_unix_ms':
                  now + const Duration(days: 365).inMilliseconds,
            })['roster'];
            directory[original.accountKeyId] = {
              'roster': roster,
              'object_version': '2',
            };
          }
        },
        clearJournal: () async => journal = null,
        install: (_) async {},
      );
      await expectLater(
        recovery.restore(rootIdentityJson: original.rootIdentityJson),
        throwsA(isA<RelayHaException>()),
      );
      final pending = AndroidMultiDeviceState.fromJson(
        multiDeviceMap(jsonDecode(journal!))['state'] as String,
      );
      final restored = await recovery.restore();
      expect(restored.deviceKeyId, pending.deviceKeyId);
      expect(restored.roster!['roster_version'], 3);
      expect(restored.roster!['devices'], hasLength(2));
    },
  );
}
