import 'dart:io';

import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/android_db_store.dart';
import 'package:envelope_app/android_inbox_refresh.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

void main() {
  const thread = (account: 'local', device: 'phone', peer: 'alice');
  const other = (account: 'local', device: 'phone', peer: 'bob');
  late AndroidInboxWindow window;
  setUp(() => window = AndroidInboxWindow(pageSize: 50));

  AndroidMessageRecord message(
    int id, {
    String peer = 'alice',
    String? group,
    bool mirror = false,
  }) => AndroidMessageRecord(
    envelopeId: 'm-$id',
    conversationId: group ?? 'account:$peer:local',
    direction: mirror ? 'outgoing' : 'incoming',
    peerKeyId: peer,
    peerDisplayName: 'Peer',
    createdAtUnixMs: id,
    messageCounter: id,
    isRead: mirror,
    text: 'message-$id',
    opaqueEnvelopeBase64: '',
  );

  int limit({
    AndroidInboxThread? active = thread,
    int? manual,
    int selected = 0,
  }) => window.limitFor(
    active: active,
    peer: thread.peer,
    manual: manual ?? window.pageSize,
    selectionSize: selected,
  );

  void receive(
    int count, {
    AndroidInboxThread? active = thread,
    int start = 1,
  }) {
    for (var i = start; i < count + start; i++) {
      window.committed(
        active: active,
        message: message(i, mirror: i.isEven),
        duplicate: false,
      );
    }
  }

  test('only fresh direct messages for the active thread grow a page', () {
    window = AndroidInboxWindow(pageSize: 7);
    window.begin(automatic: true, active: thread, cursor: null);
    receive(7);
    for (var i = 8; i < 40; i++) {
      for (final row in [
        null,
        message(i, peer: 'bob'),
        message(i, group: 'team'),
      ]) {
        window.committed(active: thread, message: row, duplicate: false);
      }
      window.committed(active: thread, message: message(1), duplicate: true);
    }
    expect(limit(), 7);
    receive(1, start: 8);
    expect(limit(), 14);
    expect(limit(active: other), 7);
    expect(limit(active: null), 7);
    expect(window.limitFor(active: thread, peer: 'bob', manual: 7), 7);
    receive(7, start: 9);
    expect(limit(), 21);
    receive(500, start: 16);
    expect(limit(), 28);
    expect(limit(manual: 63), 63);
  });

  test('only matching successive cursors can extend a recovery burst', () {
    void drain(int count, {String? cursor, String? next, int start = 1}) {
      window.begin(automatic: true, active: thread, cursor: cursor);
      receive(count, start: start);
      window.finish(next);
    }

    drain(45, next: 'page-a');
    drain(15, cursor: 'different', start: 46);
    expect(limit(), 50);
    drain(44, next: 'page-b', start: 61);
    drain(29, cursor: 'page-b', next: 'page-c', start: 105);
    expect(limit(), 100);
    drain(30, cursor: 'page-c', start: 134);
    expect(limit(), 150);
    for (var i = 0; i < 20; i++) {
      drain(0);
      drain(10, start: 164 + i * 10);
    }
    expect(limit(), 150);
    expect(limit(manual: limit() + window.pageSize), 200);
    window.reset();
    expect(limit(), 50);
    expect(limit(manual: 200), 200);
  });

  test('manual pulls and inactive drains do not grow or bridge batches', () {
    for (final automatic in [true, false]) {
      window.begin(automatic: true, active: thread, cursor: null);
      receive(49);
      window.finish('continuation');
      window.begin(
        automatic: automatic,
        active: automatic ? null : thread,
        cursor: 'continuation',
      );
      receive(80, start: 50);
      window.finish('next');
      window.begin(automatic: true, active: thread, cursor: 'next');
      receive(2, start: 130);
      expect(limit(), 50);
    }
  });

  test(
    'view changes invalidate growth, including late commits and reselection',
    () {
      for (final next in <AndroidInboxThread?>[
        null,
        other,
        (account: 'other', device: 'phone', peer: 'alice'),
        (account: 'local', device: 'tablet', peer: 'alice'),
      ]) {
        window.begin(automatic: true, active: thread, cursor: null);
        receive(50);
        receive(1, active: next, start: 51);
        receive(60, start: 52);
        window.finish('resume');
        window.begin(automatic: true, active: thread, cursor: 'resume');
        receive(1, start: 112);
        expect(limit(), 50);
        receive(70, start: 113);
        expect(limit(), 100);
        expect(limit(active: next), 50);
        window.reset();
        receive(100, start: 183);
        expect(limit(), 50);
        expect(limit(selected: 71), 100);
        expect(limit(manual: 150, selected: 71), 150);
        expect(limit(), 50);
      }
    },
  );

  test(
    'selection retains a bounded reserve until cleared even across lock',
    () {
      window.begin(automatic: true, active: thread, cursor: null);
      receive(80);
      window.finish(null);
      window.select(thread, 100);
      window.begin(automatic: true, active: thread, cursor: null);
      receive(1, start: 81);
      expect(limit(selected: 100), 150);
      expect(limit(manual: 250, selected: 100), 250);
      window.finish(null);
      window.reset(keepSelection: true);
      expect(limit(active: null, selected: 150), 150);
      expect(limit(selected: 150), 150);
      expect(limit(active: other), 50);
      window.begin(automatic: true, active: thread, cursor: null);
      receive(600, start: 82);
      expect(limit(), 300);
      window.clearSelection();
      expect(limit(), 50);
      expect(limit(manual: 250), 250);
    },
  );

  test('reselecting a stale page keeps arrivals and cannot refill the cap', () {
    window.select(thread, 100);
    window.begin(automatic: true, active: thread, cursor: null);
    receive(12);
    // SQL has advanced, but the currently presented selection is still old.
    window.select(thread, 100);
    window.select(thread, 97);
    expect(limit(selected: 100), 150);
    receive(39, start: 13);
    expect(limit(), 200);
    // A snapshot exactly equal to the reserve must not restart the cap.
    window.select(thread, 151);
    receive(300, start: 52);
    expect(limit(), 300);
    window.select(thread, 300);
    receive(100, start: 352);
    expect(limit(), 300);
    // A genuinely larger page is a new basis for the user's selection.
    window.select(thread, 350);
    receive(1, start: 452);
    expect(limit(manual: 350), 400);
    window.clearSelection();
    expect(limit(manual: 350), 350);
    window.select(other, 50);
    expect(limit(), 50);
  });

  test('SQLite pages include late older arrivals without marking reads or '
      'loading earlier history, group messages or another peer', () async {
    sqfliteFfiInit();
    final directory = await Directory.systemTemp.createTemp(
      'envelope-inbox-window-',
    );
    final db = AndroidDbStore.forTesting(
      databaseFactory: databaseFactoryFfi,
      databaseDirectory: directory.path,
    );
    addTearDown(() async {
      await db.close();
      await directory.delete(recursive: true);
    });
    await db.init('test-only-unencrypted');
    await db.upsertGroup(
      const AndroidGroupRecord(
        groupId: 'team',
        name: 'Team',
        ownerKeyId: 'alice',
        policy: AndroidGroupPolicy.normal,
        epoch: 1,
        createdAtUnixMs: 1,
        updatedAtUnixMs: 1,
      ),
    );
    Future<bool> add(AndroidMessageRecord row) =>
        db.addMessage(row, recipientIdentityKeyId: thread.device);
    for (var i = 1; i <= 17; i++) {
      await add(message(i));
    }
    await add(message(301, group: 'team'));
    await add(message(302, peer: 'bob'));

    var elapsed = Duration.zero;
    final sizes = <int>[];
    final coverage = <String>{};
    final baseline = <String>{};
    Future<void> refreshPage() async {
      sizes.add(limit());
      final current = await db.getChatPage(
        peerKeyId: thread.peer,
        limit: limit(),
      );
      final fixed = await db.getChatPage(peerKeyId: thread.peer, limit: 50);
      coverage.addAll(
        current.messages
            .where((m) => m.createdAtUnixMs > 100)
            .map((m) => m.envelopeId),
      );
      baseline.addAll(
        fixed.messages
            .where((m) => m.createdAtUnixMs > 100)
            .map((m) => m.envelopeId),
      );
    }

    final refresh = AndroidInboxRefresh(
      full: refreshPage,
      preview: refreshPage,
      elapsed: () => elapsed,
    );
    window.begin(automatic: true, active: thread, cursor: null);
    for (final i in [
      for (var i = 123; i <= 200; i++) i,
      for (var i = 122; i >= 101; i--) i,
    ]) {
      final row = message(i);
      final fresh = await add(row);
      expect(fresh, isTrue);
      window.committed(active: thread, message: row, duplicate: !fresh);
      if (i == 172 || i == 200) elapsed += const Duration(milliseconds: 350);
      await refresh.committed();
    }
    window.finish(null);
    await refresh.finish();
    expect(sizes, [50, 50, 100, 100]);
    expect(baseline.length, 78);
    expect(coverage, {for (var i = 101; i <= 200; i++) 'm-$i'});
    final page = await db.getChatPage(peerKeyId: thread.peer, limit: limit());
    expect(page.total, 117);
    expect(page.messages.map((m) => m.createdAtUnixMs), [
      for (var i = 101; i <= 200; i++) i,
    ]);
    expect(await db.getIncomingMessageCountsByPeer(), {'alice': 117, 'bob': 1});
    final team = await db.getChatPage(groupId: 'team', limit: 50);
    expect(team.messages.single.isRead, isFalse);

    final oldestSelected = page.messages.first.envelopeId;
    window.select(thread, page.messages.length);
    window.begin(automatic: true, active: thread, cursor: null);
    final newest = message(500);
    expect(await add(newest), isTrue);
    window.committed(active: thread, message: newest, duplicate: false);
    window.finish(null);
    final selectedPage = await db.getChatPage(
      peerKeyId: thread.peer,
      limit: limit(selected: page.messages.length),
    );
    final ids = selectedPage.messages.map((m) => m.envelopeId);
    expect(ids, containsAll([oldestSelected, newest.envelopeId]));
    window.clearSelection();
    expect(limit(), 100);
    window.reset();
    expect(limit(), 50);
  });
}
