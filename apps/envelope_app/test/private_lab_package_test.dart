import 'package:envelope_app/main.dart' show privateLabPackage;
import 'package:flutter_test/flutter_test.dart';

void main() {
  String select(int mask) => privateLabPackage(
    second: mask & 1 != 0,
    third: mask & 2 != 0,
    fourth: mask & 4 != 0,
    fifth: mask & 8 != 0,
    sixth: mask & 16 != 0,
    seventh: mask & 32 != 0,
    eighth: mask & 64 != 0,
    ninth: mask & 128 != 0,
  );

  test('private package IDs are fixed for the first nine lab runs', () {
    const base = 'com.iamlouis.envelope.lab';
    expect(select(0), base);
    for (var i = 2; i <= 9; i++) {
      expect(select(1 << (i - 2)), '$base$i');
    }
  });

  test('every conflicting combination is rejected before opening files', () {
    var conflicts = 0;
    for (var mask = 1; mask < 256; mask++) {
      if (mask & (mask - 1) == 0) continue;
      expect(() => select(mask), throwsStateError, reason: 'mask $mask');
      conflicts++;
    }
    expect(conflicts, 247);
  });
}
