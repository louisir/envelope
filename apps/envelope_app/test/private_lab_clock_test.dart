import 'dart:convert';
import 'dart:isolate';

import 'package:envelope_app/main.dart' show PrivateLabClock;
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('probe and send stamps use one independent monotonic clock', () async {
    final clock = PrivateLabClock.process;
    final first = clock.probe();
    expect(first.keys, unorderedEquals(['mono_ms', 'mono_session']));
    expect(first['mono_session'], matches(RegExp(r'^[0-9a-f]{32}$')));
    expect(first['mono_ms'], isNonNegative);
    final sent = {'type': 'send', ...clock.stamp('click')};
    expect(sent, isNot(contains('feedback_ms')));
    expect(sent, isNot(contains('feedback_mono_ms')));
    await Future<void>.delayed(const Duration(milliseconds: 10));
    sent.addAll(clock.stamp('feedback'));
    sent.addAll(clock.stamp('queued'));
    final last = PrivateLabClock.process.probe();
    expect(last['mono_session'], first['mono_session']);
    expect(sent['mono_session'], first['mono_session']);
    expect(sent['feedback_mono_ms'], greaterThan(sent['click_mono_ms']!));
    var previous = first['mono_ms'] as int;
    for (final phase in ['click', 'feedback', 'queued']) {
      expect(sent['${phase}_ms'], isA<int>());
      final mono = sent['${phase}_mono_ms'] as int;
      expect(mono, greaterThanOrEqualTo(previous));
      previous = mono;
    }
    expect(last['mono_ms'], greaterThanOrEqualTo(previous));
    // A fresh app isolate must never be aligned with the old session.
    final other = await Isolate.run(() => PrivateLabClock.process.probe());
    expect(other['mono_session'], isNot(first['mono_session']));
  });

  for (final order in [
    ['visible', 'ack'],
    ['ack', 'visible'],
  ]) {
    test('stored, ${order.join(', ')} and final row retain event times', () {
      final clock = PrivateLabClock.process;
      final row = {'type': 'receive', ...clock.stamp('stored')};
      final records = [
        jsonEncode({...row, 'type': 'stored'}),
      ];
      for (final phase in order) {
        row.addAll(clock.stamp(phase));
        records.add(jsonEncode({...row, 'type': phase}));
      }
      records.add(jsonEncode(row));
      final phases = ['stored', ...order];
      for (final (index, line) in records.indexed) {
        final record = jsonDecode(line) as Map<String, dynamic>;
        expect(record['mono_session'], clock.probe()['mono_session']);
        for (final (offset, phase) in phases.indexed) {
          for (final key in ['${phase}_ms', '${phase}_mono_ms']) {
            if (offset > index) {
              expect(record, isNot(contains(key)));
            } else {
              expect(record[key], isA<int>());
              expect(record[key], row[key]);
            }
          }
        }
      }
    });
  }
}
