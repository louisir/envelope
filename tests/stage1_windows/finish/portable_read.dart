import 'dart:convert';
import 'dart:ffi';
import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:envelope_app/main.dart' as host;
import 'package:envelope_app/envelope_native.dart';

void main() {
  final native = EnvelopeNative.fromLibrary(
    DynamicLibrary.open(Platform.environment['ENVELOPE_HA_FFI_LIBRARY']!),
  );
  final input = Directory(Platform.environment['ENVELOPE_PORTABLE_TEST_DIR']!);
  String read(String name) => File.fromUri(input.uri.resolve('$name.json')).readAsStringSync();
  final expected = jsonDecode(read('expected')) as Map<String, dynamic>;
  for (final version in [1, 2]) {
    test('Windows v$version portable backup after unsupported version', () {
      expect(
        () => host.decodeLabPortable(native, read('unknown-$version')),
        throwsA(isA<EnvelopeNativeException>()),
      );
      final result = host.decodeLabPortable(native, read('v$version'));
      expect(result, {
        ...expected,
        'remark': '备注-17',
        'interval': 12,
        'retention': 3,
      });
    });
  }
}
