import 'dart:convert';

import 'package:envelope_app/offline_stream_header.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  const magic = ['ENVELOPE_STREAM_V1', 'ENVELOPE_GROUP_STREAM_V1'];
  for (final type in magic) {
    test('$type recognizes Windows and Android headers', () {
      for (final eol in ['\r\n', '\n']) {
        for (final suffix in ['', 'first-part']) {
          final prefix = ascii.encode('$type$eol$suffix').take(type.length + 2);
          expect(hasOfflineStreamHeader(prefix.toList(), type), isTrue);
        }
      }
    });
    test('$type rejects incomplete or ambiguous headers', () {
      final other = magic.firstWhere((s) => s != type);
      for (final input in [
        '',
        type,
        '$type\r',
        '$type\rX',
        '$type \n',
        '$type-extra\n',
        'X$type\n',
        '$other\r\n',
      ]) {
        expect(hasOfflineStreamHeader(ascii.encode(input), type), isFalse);
      }
    });
  }
}
