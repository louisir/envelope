import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';

import 'android_db_store.dart';
import 'android_multi_device.dart';
import 'android_p2p.dart';
import 'android_relay_ha_adapter.dart';
import 'android_relay_ha_client.dart';
import 'envelope_native.dart';
import 'relay_ha_json.dart';

typedef DeviceRouteRow = Map<String, Object?>;
typedef _Proof = ({String account, String contact, String? binding});

/// A transport ACK, even a positive ACK, does not prove a committed delivery.
enum DeviceRouteOutcome {
  skipped,
  signedDelivery,
  signedRejection,
  signedDeferral,
  mailboxSubmitted,
}

/// Sender path for a staged multi-device child. Only a transport carrying the
/// recipient's signed v2 result may supply [direct]. The legacy ACK listener
/// must not be used here. The caller owns cooldown and the active account.
class AndroidMultiDeviceRoutes {
  AndroidMultiDeviceRoutes({
    required this.client,
    required this.db,
    required this.native,
    required this.clusterId,
    required this.isCurrent,
    required this.direct,
    required this.submit,
    this.endpoints,
  });

  final Map<String, DeviceRouteRow>? endpoints;
  final AndroidMultiDevice client;
  final AndroidDbStore db;
  final EnvelopeNative native;
  final String clusterId;
  final bool Function() isCurrent;
  final Future<String?> Function(String ticket, DeviceRouteRow original) direct;
  final Future<void> Function(DeviceRouteRow original) submit;

  void _guard() {
    if (!isCurrent()) throw StateError('Inactive device session');
  }

  Future<bool> _eligible(DeviceRouteRow original) async {
    _guard();
    final value = await db.relayHa.freshOutgoing(original);
    _guard();
    if (value == null) return false;
    final row = value.row;
    for (final key in const [
      'sender_key_id',
      'recipient_key_id',
      'envelope_id',
      'operation_id',
      'logical_message_id',
      'cluster_id',
      'envelope_sha256',
      'created_at',
      'not_after',
      'envelope_b64',
    ]) {
      if (row[key] != original[key]) {
        throw StateError('Changed staged envelope');
      }
    }
    final retry = value.retry();
    final now = client.clock();
    return const ['pending', 'deferred'].contains(row['delivery_state']) &&
        row['storage_state'] != 'replicated' &&
        (row['not_after'] as int) > now &&
        retry?['blocked'] != true &&
        ((retry?['next_attempt_at'] as int?) ?? 0) <= now;
  }

  Future<bool> _active(DeviceRouteRow row, _Proof pin) async {
    _guard();
    final key = row['recipient_key_id'] as String;
    if (!await client.retryTargetActive(
      deviceKeyId: key,
      accountKeyId: pin.account,
      contactJson: pin.contact,
      binding: pin.binding,
    )) {
      return false;
    }
    _guard();
    if (await db.multiDeviceRecipient(key) != pin) {
      throw StateError('Changed original recipient');
    }
    return _eligible(row);
  }

  String? _ticket(DeviceRouteRow endpoint, _Proof pin, String device) {
    final roster = client.state.rosters[pin.account];
    final contact = multiDeviceMap(decodeRelayJson(pin.contact));
    final verified = native.haV2({
      'op': 'verify_device_endpoint',
      'contact': contact,
      'endpoint': endpoint,
    });
    if (multiDeviceCanonical(verified) != multiDeviceCanonical(endpoint) ||
        roster == null ||
        verified['device_id'] != device ||
        verified['device_list_version'] != roster['roster_version'] ||
        verified['owner_identity_key_id'] != contact['key_id']) {
      return null;
    }
    final session = verified['session_id'];
    final ticket = verified['p2p_ticket'];
    final start = verified['created_at_unix_ms'];
    final end = verified['expires_at_unix_ms'];
    final now = client.clock();
    if (session is! String ||
        session.trim().isEmpty ||
        ticket is! String ||
        ticket.length > 8192 ||
        start is! int ||
        end is! int ||
        start > now + 60000 ||
        end <= now ||
        end - start > const Duration(minutes: 30).inMilliseconds) {
      return null;
    }
    final parsed = AndroidP2pTicket.parse(ticket);
    // Legacy parsing tolerates numeric coercion and duplicate fields.
    final body = multiDeviceMap(
      decodeRelayJson(
        utf8.decode(
          base64Url.decode(ticket.substring(ticket.indexOf('.') + 1)),
        ),
      ),
    );
    if (body['version'] is! int ||
        body['port'] is! int ||
        body['device_id'] != device ||
        body['created_at_unix_ms'] is! int ||
        body['expires_at_unix_ms'] is! int ||
        parsed.port < 1024 ||
        parsed.createdAtUnixMs > start ||
        parsed.createdAtUnixMs < 1 ||
        parsed.expiresAtUnixMs <= now ||
        parsed.expiresAtUnixMs - parsed.createdAtUnixMs >
            const Duration(minutes: 30).inMilliseconds ||
        body['addrs'] is! List ||
        (body['addrs'] as List).length > 8 ||
        !(body['addrs'] as List).every(_lanAddress)) {
      return null;
    }
    return ticket;
  }

  static bool _lanAddress(Object? value) {
    if (value is! String) return false;
    final addr = InternetAddress.tryParse(value);
    if (addr == null ||
        addr.type != InternetAddressType.IPv4 ||
        addr.address != value) {
      return false;
    }
    final bytes = addr.rawAddress;
    return bytes[0] == 10 ||
        bytes[0] == 172 && bytes[1] >= 16 && bytes[1] <= 31 ||
        bytes[0] == 192 && bytes[1] == 168;
  }

  // The caller supplies an already active, device-specific listener ticket.
  // Registration is not delivery. Confirm the exact same signed endpoint by
  // querying the current directory, not by trusting an HTTP success.
  Future<void> register(String localTicket) async {
    _guard();
    final state = client.state;
    Future<DeviceRouteRow> read() => client.request(
      'v2/routes/lookup',
      'lookup_route',
      {'owner_key_id': state.deviceKeyId, 'device_id': state.deviceId},
      state.deviceIdentityJson,
      state.deviceKeyId,
      'POST',
    );
    Future<DeviceRouteRow> active() async {
      _guard();
      final roster = await client.lookup(state.accountContact);
      _guard();
      if (!(roster['devices'] as List).any(
        (c) =>
            multiDeviceCanonical(c) == multiDeviceCanonical(state.certificate),
      )) {
        throw const RelayHaException('INACTIVE_DEVICE');
      }
      return roster;
    }

    final previous = await read();
    final version = previous['object_version'];
    if (version is! String || !RegExp(r'^(0|[1-9][0-9]*)$').hasMatch(version)) {
      throw const FormatException('Missing route object version');
    }
    final current = await active();
    final created = native.createDeviceEndpointUpdate(
      identityJson: state.deviceIdentityJson,
      deviceId: state.deviceId,
      p2pTicket: localTicket,
      sessionId: multiDeviceId(),
      deviceListVersion: current['roster_version'] as int,
    );
    final endpoint = multiDeviceMap(decodeRelayJson(created.endpointJson));
    final proof = (
      account: state.accountKeyId,
      contact: created.ownerContactJson,
      binding: multiDeviceBinding(state.certificate!),
    );
    if (_ticket(endpoint, proof, state.deviceId) != localTicket) {
      throw const FormatException('Invalid device listener');
    }
    _guard();
    await client.request(
      'v2/devices/register',
      'register_route',
      {
        'owner_contact': decodeRelayJson(created.ownerContactJson),
        'endpoint': endpoint,
        'expected_version': version,
      },
      state.deviceIdentityJson,
      state.deviceKeyId,
      'PUT',
    );
    _guard();
    final confirmed = (await read())['endpoint'];
    await active();
    if (multiDeviceCanonical(confirmed) != multiDeviceCanonical(endpoint) ||
        _ticket(endpoint, proof, state.deviceId) != localTicket) {
      throw const FormatException('Device publication not confirmed');
    }
  }

  Future<DeviceRouteOutcome> send(DeviceRouteRow staged) async {
    final row = Map<String, Object?>.unmodifiable(staged);
    final state = client.state;
    if (row['sender_key_id'] != state.deviceKeyId ||
        row['cluster_id'] != clusterId) {
      throw StateError('Wrong device or cluster');
    }
    if (!await _eligible(row)) return DeviceRouteOutcome.skipped;
    final target = row['recipient_key_id'] as String;
    final pin = await db.multiDeviceRecipient(target);
    if (pin == null || pin.binding == null || !await _active(row, pin)) {
      return DeviceRouteOutcome.skipped;
    }
    final hash = sha256.convert(
      base64Url.decode(base64Url.normalize(row['envelope_b64'] as String)),
    );
    if (base64Url.encode(hash.bytes).replaceAll('=', '') !=
        row['envelope_sha256']) {
      throw StateError('Corrupt staged envelope');
    }
    final device = (decodeRelayJson(pin.binding!) as List)[2] as String;
    // A cache hit is only a hint. Revalidate the device signature,
    // certificate, current roster version and expiry on every attempt.
    final cache = endpoints;
    String? attempted;
    Future<DeviceRouteOutcome?> attempt(DeviceRouteRow? endpoint) async {
      String? ticket;
      if (endpoint != null) {
        try {
          ticket = _ticket(endpoint, pin, device);
        } on EnvelopeNativeException {
          ticket = null;
        } on FormatException {
          ticket = null;
        } on AndroidP2pException {
          ticket = null;
        } on TypeError {
          ticket = null;
        }
      }
      if (ticket != null && ticket != attempted) {
        attempted = ticket;
        if (cache != null) {
          if (cache.length >= 128) cache.remove(cache.keys.first);
          cache[target] = Map.unmodifiable(endpoint!);
        }
        String? reply;
        try {
          reply = await direct(ticket, row);
        } on IOException {
          reply = null;
        } on TimeoutException {
          reply = null;
        } on AndroidP2pException {
          reply = null;
        }
        _guard();
        if (reply != null && reply.length <= 16384) {
          DeviceRouteRow? proof;
          final contact = decodeRelayJson(pin.contact);
          try {
            proof = native.haV2({
              'op': 'verify_result',
              'result': decodeRelayJson(reply),
              'contact': contact,
              'binding': AndroidRelayHaAdapter.binding(row),
            });
          } on EnvelopeNativeException {
            proof = null;
          } on FormatException {
            proof = null;
          }
          if (proof != null &&
              BigInt.parse(proof['received_at'] as String) <
                  BigInt.from(row['not_after'] as int)) {
            await db.relayHa.applyRecipientResult(
              jsonEncode(proof),
              verify: (json) async => native.haV2({
                'op': 'verify_result',
                'result': decodeRelayJson(json),
                'contact': contact,
                'binding': AndroidRelayHaAdapter.binding(row),
              }),
            );
            _guard();
            final stored = await db.relayHa.freshOutgoing(row);
            _guard();
            if (stored?.row['delivery_state'] == 'delivered') {
              return DeviceRouteOutcome.signedDelivery;
            }
            if (stored?.row['delivery_state'] == 'rejected') {
              return DeviceRouteOutcome.signedRejection;
            }
            if (stored?.row['delivery_state'] == 'deferred') {
              await db.relayHa.recordOutgoingFailure(
                row,
                code: 'DEVICE_DEFERRED',
                retryable: true,
                now: client.clock(),
              );
              return DeviceRouteOutcome.signedDeferral;
            }
            return DeviceRouteOutcome.skipped;
          }
        }
        // A timeout or invalid ACK is ambiguous. The original may already be
        // committed. Check the same child and both rosters again before relay.
        cache?.remove(target);
        if (!await _active(row, pin)) return DeviceRouteOutcome.skipped;
      }
      return null;
    }

    final prior = cache?[target];
    if (prior != null) {
      final settled = await attempt(prior);
      if (settled != null) return settled;
      cache?.remove(target);
    }
    DeviceRouteRow? endpoint;
    try {
      final response = await client.request(
        'v2/routes/lookup',
        'lookup_route',
        {'owner_key_id': target, 'device_id': device},
        state.deviceIdentityJson,
        state.deviceKeyId,
        'POST',
      );
      if (response['endpoint'] is Map) {
        endpoint = multiDeviceMap(response['endpoint']);
      }
    } on RelayHaException catch (error) {
      if (error.code != 'TRANSPORT_ERROR') rethrow;
    }
    if (!await _active(row, pin)) return DeviceRouteOutcome.skipped;
    final routed = await attempt(endpoint);
    if (routed != null) return routed;
    await submit(row);
    return DeviceRouteOutcome.mailboxSubmitted;
  }
}
