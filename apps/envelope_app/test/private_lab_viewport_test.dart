import 'package:envelope_app/android_chat_store.dart';
import 'package:envelope_app/main.dart'
    show privateLabTileInViewport, privateLabSameTileMessage;
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

void main() {
  setUp(() {
    TestWidgetsFlutterBinding.ensureInitialized()
        .handleAppLifecycleStateChanged(AppLifecycleState.resumed);
  });

  testWidgets('a recycled element must not report the previous tile', (
    tester,
  ) async {
    late BuildContext current;
    late AndroidMessageRecord painted;
    const firstTile = AndroidMessageRecord(
      envelopeId: 'first',
      conversationId: 'account:alice:bob',
      peerKeyId: 'alice',
      direction: 'incoming',
      createdAtUnixMs: 1,
      messageCounter: 1,
      peerDisplayName: 'Peer',
      text: 'same text',
      opaqueEnvelopeBase64: '',
      isRead: false,
    );
    Widget list(AndroidMessageRecord record) => MaterialApp(
      home: ListView(
        children: [
          Builder(
            builder: (context) {
              current = context;
              painted = record;
              return SizedBox(height: 40, child: Text(record.text));
            },
          ),
        ],
      ),
    );
    await tester.pumpWidget(list(firstTile));
    final context = current;
    expect(privateLabTileInViewport(context), isTrue);
    await tester.pumpWidget(list(firstTile.copyWith(isRead: true)));
    expect(identical(current, context), isTrue);
    expect(privateLabSameTileMessage(firstTile, painted), isTrue);
    for (final key in [
      'envelope_id',
      'peer_key_id',
      'conversation_id',
      'direction',
      'text',
    ]) {
      await tester.pumpWidget(
        list(
          AndroidMessageRecord.fromJson({
            ...firstTile.toJson(),
            key: 'different',
          }),
        ),
      );
      expect(identical(current, context), isTrue);
      expect(privateLabTileInViewport(current), isTrue);
      expect(
        privateLabSameTileMessage(firstTile, painted),
        isFalse,
        reason: key,
      );
    }
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
    expect(privateLabTileInViewport(current), isFalse);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    expect(privateLabTileInViewport(current), isFalse);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
  });

  testWidgets('a tile without a vertical chat viewport is never counted', (
    tester,
  ) async {
    late BuildContext current;
    await tester.pumpWidget(
      MaterialApp(
        home: Builder(
          builder: (context) {
            current = context;
            return const SizedBox.expand();
          },
        ),
      ),
    );
    expect(privateLabTileInViewport(current), isFalse);
  });

  for (final reverse in [false, true]) {
    testWidgets('tile clipped by scroll viewport reverse=$reverse', (
      tester,
    ) async {
      final contexts = <int, BuildContext>{};
      await tester.pumpWidget(
        MaterialApp(
          home: Center(
            child: SizedBox(
              width: 200,
              height: 100,
              child: ListView.builder(
                itemExtent: 40,
                itemCount: 12,
                reverse: reverse,
                itemBuilder: (context, index) => Builder(
                  builder: (context) {
                    contexts[index] = context;
                    return const SizedBox.expand();
                  },
                ),
              ),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      expect(privateLabTileInViewport(contexts[0]!), isTrue);
      expect(privateLabTileInViewport(contexts[2]!), isTrue);
      // The viewport is centered: row 3 is on screen but outside the list.
      expect(privateLabTileInViewport(contexts[3]!), isFalse);
      final previous = contexts[0]!;
      Navigator.of(previous).push<void>(
        MaterialPageRoute<void>(builder: (_) => const SizedBox.shrink()),
      );
      await tester.pumpAndSettle();
      expect(privateLabTileInViewport(previous), isFalse);
      await tester.pumpWidget(const SizedBox.shrink());
      expect(privateLabTileInViewport(previous), isFalse);
    });
  }
}
