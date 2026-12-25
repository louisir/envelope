import 'dart:convert';
import 'dart:io';

import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/main.dart'
    show PrivateLabClock, PrivateLabUiSource;
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';

const account = 'private-account';
const peer = 'private-peer';

String logical(int i) => i.toRadixString(16).padLeft(32, '0');
String wire(int i) =>
    'abcbde12-0000-4000-8000-${i.toString().padLeft(12, '0')}';

class _Fixture {
  final source = PrivateLabUiSource();
  final clock = PrivateLabClock.process;
  final inbox = <String, Map<String, Object?>>{};
  final writes = <String>[];
  bool active = true;

  AndroidMessageRecord commit(
    int i, {
    String contact = peer,
    String conversation = 'account:$account:$peer',
    String? text,
  }) {
    final mirror = i.isOdd;
    final message = AndroidMessageRecord(
      envelopeId: '${mirror ? account : contact}:${logical(i)}',
      conversationId: conversation,
      direction: mirror ? 'outgoing' : 'incoming',
      peerKeyId: contact,
      peerDisplayName: 'private-display-name',
      createdAtUnixMs: 1,
      messageCounter: i,
      text: text ?? 'LAB-private-body-$i',
      opaqueEnvelopeBase64: '',
    );
    inbox[message.envelopeId] = {
      ...clock.stamp('stored'),
      'text': message.text,
      'logical_message_id': logical(i),
      'envelope_id': wire(i),
      'direction': message.direction,
      'unexported': 'private-metadata',
    };
    return message;
  }

  void observe(
    List<AndroidMessageRecord> messages, {
    void Function(String)? append,
  }) => source.observe(
    active: () => active,
    clock: clock,
    account: account,
    peer: peer,
    messages: messages,
    stored: inbox,
    append: append ?? writes.add,
  );

  List<dynamic> get rows => writes
      .expand(const LineSplitter().convert)
      .map(jsonDecode)
      .toList(growable: false);
}

// A post-frame observer must never request extra rendering by itself.
Future<void> drawFrame(WidgetTester tester) async {
  tester.binding.scheduleFrame();
  await tester.pump();
}

void main() {
  testWidgets('only loaded page, including items outside the viewport', (
    tester,
  ) async {
    final fixture = _Fixture();
    final all = List.generate(100, (i) => fixture.commit(i));
    final page = all.take(50).toList();
    final original = jsonEncode(fixture.inbox);
    final built = <int>{};
    await tester.pumpWidget(
      Directionality(
        textDirection: TextDirection.ltr,
        child: Builder(
          builder: (context) {
            final list = ListView.builder(
              itemCount: page.length,
              itemExtent: 120,
              itemBuilder: (_, index) {
                built.add(index);
                return const SizedBox();
              },
            );
            fixture.observe(page);
            expect(fixture.writes, isEmpty);
            return list;
          },
        ),
      ),
    );
    expect(built, isNotEmpty);
    expect(built, hasLength(lessThan(50)));
    expect(fixture.writes, hasLength(1));
    expect(fixture.writes.single.endsWith('\n'), isTrue);
    expect(fixture.writes.single, isNot(contains('private')));
    expect(jsonEncode(fixture.inbox), original);
    final rows = fixture.rows;
    expect(rows, hasLength(50));
    final session = fixture.clock.probe()['mono_session'];
    for (final (i, row) in rows.indexed) {
      expect(row, {
        'type': 'ui_source',
        'mono_session': session,
        'ui_source_ms': rows.first['ui_source_ms'],
        'ui_source_mono_ms': rows.first['ui_source_mono_ms'],
        'logical_message_id': logical(i),
        'envelope_id': wire(i),
        'direction': i.isOdd ? 'outgoing' : 'incoming',
      });
      final stored = fixture.inbox[page[i].envelopeId]!;
      expect(
        row['ui_source_mono_ms'],
        greaterThanOrEqualTo(stored['stored_mono_ms']!),
      );
      expect(row['ui_source_ms'], isPositive);
    }
    fixture.observe([...page, page[0]]);
    fixture.observe(all.sublist(25, 75));
    fixture.observe(all.sublist(25, 75));
    await drawFrame(tester);
    expect(fixture.writes, hasLength(2));
    expect(fixture.rows.map((r) => r['envelope_id']), List.generate(75, wire));
  });

  testWidgets('overlapping 50-row pages retain first observations of 100', (
    tester,
  ) async {
    final fixture = _Fixture();
    final page = <AndroidMessageRecord>[];
    for (var end = 10; end <= 100; end += 10) {
      for (var i = end - 10; i < end; i++) {
        page.insert(0, fixture.commit(i));
      }
      fixture.observe(page.take(50).toList());
      await drawFrame(tester);
      expect(fixture.rows, hasLength(end));
    }
    expect(fixture.writes, hasLength(10));
    expect(
      fixture.rows.map((row) => row['envelope_id']),
      unorderedEquals(List.generate(100, wire)),
    );
  });

  testWidgets('stale or inactive frames cannot claim the first observation', (
    tester,
  ) async {
    final fixture = _Fixture();
    final message = fixture.commit(1);
    fixture.active = false;
    fixture.observe([message]);
    fixture.active = true;
    await drawFrame(tester);
    fixture.observe([message]);
    fixture.active = false;
    await drawFrame(tester);
    expect(fixture.writes, isEmpty);
    fixture.active = true;
    fixture.observe([message, message]);
    await drawFrame(tester);
    expect(fixture.rows.single['envelope_id'], wire(1));
  });

  testWidgets('unbound, stale, inconsistent and non-lab messages stay absent', (
    tester,
  ) async {
    final fixture = _Fixture();
    final messages = [
      fixture.commit(0, text: 'private'),
      fixture.commit(1, contact: 'private-other'),
      fixture.commit(2, conversation: 'other'),
      for (var i = 3; i <= 10; i++) fixture.commit(i),
    ];
    Map<String, Object?> row(int i) => fixture.inbox[messages[i].envelopeId]!;
    row(3)['mono_session'] = 'another-process';
    row(4)['stored_mono_ms'] = 1 << 60;
    row(5)['text'] = 'LAB-private-different';
    row(6)['direction'] = 'outgoing';
    row(7)['envelope_id'] = 'private-account';
    row(8)['logical_message_id'] = logical(9);
    row(9).remove('stored_mono_ms');
    fixture.inbox.remove(messages[10].envelopeId);
    fixture.observe(messages);
    await drawFrame(tester);
    expect(fixture.writes, isEmpty);
  });

  testWidgets('failed append remains missing across subsequent frames', (
    tester,
  ) async {
    final fixture = _Fixture();
    final message = fixture.commit(2);
    var attempts = 0;
    fixture.observe(
      [message],
      append: (_) {
        attempts++;
        throw const FileSystemException();
      },
    );
    await drawFrame(tester);
    fixture.observe([message]);
    await drawFrame(tester);
    expect(attempts, 1);
    expect(fixture.writes, isEmpty);
  });
}
