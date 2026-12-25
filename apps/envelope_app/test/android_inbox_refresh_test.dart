import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/android_inbox_refresh.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  late AndroidInboxRefresh refresh;
  late List<String> calls;
  late int now;

  setUp(() {
    calls = [];
    now = 0;
    refresh = AndroidInboxRefresh(
      elapsed: () => Duration(milliseconds: now),
      full: () async {
        calls.add('full');
        now += 250;
      },
      preview: () async {
        calls.add('preview');
        now += 10;
      },
    );
  });

  test('an empty drain does no work and a single message renders immediately',
      () async {
    await refresh.finish();
    expect(calls, isEmpty);
    await refresh.committed();
    expect(calls, ['full']);
    await refresh.finish();
    expect(calls, ['full']);
  });

  test('previews are bounded and cannot suppress final reconciliation',
      () async {
    await refresh.committed();
    now += 349;
    await refresh.committed();
    expect(calls, ['full']);
    now++;
    await refresh.committed();
    expect(calls, ['full', 'preview']);
    now += 350;
    await refresh.committed();
    await refresh.finish();
    await refresh.finish();
    expect(calls, ['full', 'preview', 'preview', 'full']);
  });

  test('short burst skips previews but includes the final message', () async {
    for (var i = 0; i < 100; i++) {
      await refresh.committed();
    }
    await refresh.finish();
    expect(calls, ['full', 'full']);
  });

  test('preview never renders or marks read after a view change', () async {
    final store = AndroidChatStore.empty();
    AndroidInboxView view({
      String peer = 'alice',
      int generation = 1,
      String device = 'phone',
      int limit = 30,
    }) => (
      peer: peer,
      limit: limit,
      store: store,
      generation: generation,
      account: 'local',
      device: device,
    );
    AndroidInboxView? current;
    final marked = <String>[];
    Future<void> preview(AndroidInboxView? next) => previewAndroidInbox(
      visible: () => current,
      load: (before) async {
        calls.add('query');
        current = next;
        return before.peer;
      },
      show: (before, peer) => marked.add(peer),
    );
    await preview(null);
    expect(calls, isEmpty);
    for (final next in [
      null,
      view(peer: 'bob'),
      view(device: 'new'),
      view(generation: 2),
      view(limit: 60),
    ]) {
      current = view();
      await preview(next);
    }
    expect(marked, isEmpty);
    current = view();
    await preview(view());
    expect(marked, ['alice']);
  });
}
