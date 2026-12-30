import 'dart:math';
import 'dart:typed_data';

import 'package:envelope_app/android_secure_store.dart';
import 'package:envelope_app/legacy_envelope_reader.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  for (final declared in [true, false]) {
    for (final delta in [-1, 0, 1]) {
      test('legacy envelope size declared=$declared offset=$delta', () async {
        const limit = 32 * 1024 * 1024;
        final size = limit + delta;
        var count = 0;
        final result = readLegacyEnvelope(
          declaredSize: declared ? size : null,
          read: (offset, length) async {
            expect(offset, count);
            expect(length, inInclusiveRange(1, 1024 * 1024));
            final actual = min(length, size - offset);
            count += actual;
            return Uint8List(actual);
          },
        );
        if (delta > 0) {
          await expectLater(result, throwsA(isA<SecureStoreException>()));
          expect(count, declared ? 0 : limit + 1);
        } else {
          expect((await result).length, size);
          expect(count, size);
        }
      });
    }
  }
  test('reject changed length and overlong provider response', () async {
    for (final actual in [3, 5, 64]) {
      await expectLater(
        readLegacyEnvelope(
          declaredSize: 4,
          read: (offset, length) async => Uint8List(actual),
        ),
        throwsA(isA<SecureStoreException>()),
      );
    }
  });
}
