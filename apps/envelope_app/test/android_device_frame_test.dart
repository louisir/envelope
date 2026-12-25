import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:envelope_app/android_p2p.dart';
import 'package:flutter_test/flutter_test.dart';

Future<String> reply(String ack, {int? declared}) async {
  final listener = await ServerSocket.bind(InternetAddress.loopbackIPv4, 0);
  final peer = listener.first;
  final sender = await Socket.connect(listener.address, listener.port);
  final receiver = await peer;
  try {
    final request = AndroidDeviceFrame.exchange(
      sender,
      Uint8List.fromList([1, 2]),
      'expected',
    );
    expect(await AndroidDeviceFrame.receive(receiver), [1, 2]);
    final bytes = utf8.encode(ack);
    receiver.add(
      (ByteData(
        4,
      )..setUint32(0, declared ?? bytes.length)).buffer.asUint8List(),
    );
    receiver.add(bytes);
    receiver.close().ignore();
    return await request;
  } finally {
    sender.destroy();
    receiver.destroy();
    await listener.close();
  }
}

void main() {
  const result = {
    'version': 2,
    'signature': 'placeholder',
    'envelope_id': 'expected',
  };
  const ack = {
    'version': 1,
    'status': 'ok',
    'envelope_id': 'expected',
    'recipient_result': result,
  };
  for (final entry in {
    'missing result': {...ack, 'recipient_result': null},
    'different outer id': {...ack, 'envelope_id': 'other'},
    'different inner id': {
      ...ack,
      'recipient_result': {...result, 'envelope_id': 'other'},
    },
    'missing signature': {
      ...ack,
      'recipient_result': {...result}..remove('signature'),
    },
    'empty signature': {
      ...ack,
      'recipient_result': {...result, 'signature': ''},
    },
    'wrong status': {...ack, 'status': 'error'},
    'multiple results': {
      ...ack,
      'recipient_results': [result],
    },
  }.entries) {
    test('device frame rejects ${entry.key}', () async {
      await expectLater(reply(jsonEncode(entry.value)), throwsFormatException);
    });
  }
  test('device frame allows absent optional list as null before signature verification', () async {
    expect(
      jsonDecode(await reply(jsonEncode({...ack, 'recipient_results': null}))),
      result,
    );
  });
  test('device frame rejects duplicate ACK keys', () async {
    await expectLater(
      reply('{"version":1,${jsonEncode(ack).substring(1)}'),
      throwsFormatException,
    );
  });
  for (final length in [16385, 32]) {
    test('device frame rejects oversized or truncated ACK ($length)', () async {
      await expectLater(
        reply('{}', declared: length),
        throwsA(isA<AndroidP2pException>()),
      );
    });
  }
}
