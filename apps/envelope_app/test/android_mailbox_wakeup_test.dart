import 'dart:async';

import 'package:envelope_app/android_mailbox_wakeup.dart';
import 'package:envelope_app/android_relay_ha_client.dart';
import 'package:flutter_test/flutter_test.dart';

typedef _Hint = ({String revision, bool changed});

class _WaitClient extends Fake implements AndroidRelayHaClient {
  final revisions = <String>[];
  final waits = <Completer<_Hint?>>[];
  int cancellations = 0;

  @override
  Uri get activeBaseUri => Uri.parse('https://relay.test/');

  @override
  void cancelMailboxWait() => cancellations++;

  @override
  Future<_Hint?> waitForMailbox({
    required String actorId,
    required String identityJson,
    required String revision,
  }) {
    revisions.add(revision);
    final result = Completer<_Hint?>();
    waits.add(result);
    return result.future;
  }
}

class _Scenario {
  _Scenario(this.tester) {
    monitor = AndroidMailboxWakeup(
      () => wakes++,
      canWake: () => allowed,
      onDispatch: samples.add,
      stopwatch: tester.binding.clock.stopwatch,
    );
  }

  final WidgetTester tester;
  final client = _WaitClient();
  late final AndroidMailboxWakeup monitor;
  final samples = <AndroidWakeTiming?>[];
  bool allowed = true;
  int wakes = 0;

  Future<void> arm() =>
      monitor.arm(client: client, actorId: 'a', identityJson: '{}');

  Future<void> tick(int ms) => tester.pump(Duration(milliseconds: ms));

  Future<void> change(String revision, int waitMs) async {
    final armed = arm();
    await tick(waitMs);
    client.waits.last.complete((revision: revision, changed: true));
    await armed;
  }

  Future<void> establish() async {
    await change('a' * 64, 100);
    await tick(50);
    expect(wakes, 1);
    wakes = 0;
    samples.clear();
  }
}

void main() {
  testWidgets(
    'initial and rapid changes keep 50 ms, established wait wakes next turn',
    (tester) async {
      final s = _Scenario(tester);
      await s.change('a' * 64, 100);
      await s.tick(49);
      expect(s.wakes, 0);
      await s.tick(1);
      expect(s.samples.single, (
        changed: true,
        initial: true,
        early: false,
        waitMs: 100,
        timerMs: 50,
        gatedMs: 0,
      ));
      await s.change('b' * 64, 49);
      await s.tick(49);
      expect(s.wakes, 1);
      await s.tick(1);
      expect(s.samples.last, (
        changed: true,
        initial: false,
        early: false,
        waitMs: 49,
        timerMs: 50,
        gatedMs: 0,
      ));
      await s.change('c' * 64, 50);
      expect(s.wakes, 2);
      await s.tick(0);
      expect(s.wakes, 3);
      expect(s.samples.last, (
        changed: true,
        initial: false,
        early: true,
        waitMs: 50,
        timerMs: 0,
        gatedMs: 0,
      ));
      expect(s.client.revisions, ['', 'a' * 64, 'b' * 64]);
      s.monitor.stop();
    },
  );

  testWidgets('one in-flight wait, one scheduled wake, one gated dispatch', (
    tester,
  ) async {
    final s = _Scenario(tester);
    await s.establish();
    s.allowed = false;
    final inFlight = s.arm();
    await s.arm();
    await s.tick(75);
    s.client.waits.last.complete((revision: 'b' * 64, changed: true));
    await inFlight;
    await s.arm();
    expect(s.client.waits, hasLength(2));
    await s.tick(0);
    s.monitor.signal();
    s.monitor.signal();
    await s.tick(123);
    expect(s.samples, isEmpty);
    s.allowed = true;
    s.monitor.flush();
    s.monitor.flush();
    expect(s.wakes, 1);
    expect(s.samples.single!.early, isTrue);
    expect(s.samples.single!.gatedMs, 123);
    s.monitor.signal();
    expect(s.samples.last, isNull);
    s.monitor.stop();
  });

  testWidgets('prior ordinary signal stays ordinary when a hint coalesces', (
    tester,
  ) async {
    final s = _Scenario(tester);
    await s.establish();
    s.allowed = false;
    s.monitor.signal();
    await s.change('b' * 64, 60);
    await s.tick(0);
    s.allowed = true;
    s.monitor.flush();
    expect(s.wakes, 1);
    expect(s.samples.single, isNull);
    s.monitor.stop();
  });

  testWidgets('stop cancels a zero timer and restart requires a new revision', (
    tester,
  ) async {
    final s = _Scenario(tester);
    await s.establish();
    await s.change('b' * 64, 200);
    s.monitor.stop();
    await s.tick(0);
    expect(s.wakes, 0);
    await s.change('c' * 64, 200);
    expect(s.client.revisions.last, '');
    await s.tick(49);
    expect(s.wakes, 0);
    await s.tick(1);
    expect(s.samples.single!.initial, isTrue);
    s.allowed = false;
    await s.change('d' * 64, 300);
    await s.tick(0);
    s.monitor.stop();
    s.allowed = true;
    s.monitor.flush();
    expect(s.wakes, 1);
    expect(s.client.cancellations, 2);
  });

  testWidgets(
    'long quiet polls rearm, quick quiet poll stops and rate limits remain',
    (tester) async {
      final s = _Scenario(tester);
      await s.establish();
      final pending = s.arm();
      for (var i = 0; i < 3; i++) {
        await s.tick(4500);
        s.client.waits.last.complete((revision: 'a' * 64, changed: false));
        await s.tick(0);
        expect(s.client.waits, hasLength(3 + i));
      }
      await s.tick(3999);
      s.client.waits.last.complete((revision: 'a' * 64, changed: false));
      await pending;
      await s.tick(5000);
      expect(s.client.waits, hasLength(5));
      expect(s.wakes, 0);
      final busy = s.arm();
      s.client.waits.last.completeError(
        const RelayHaException(
          'RATE_LIMITED',
          retryAfter: Duration(seconds: 9),
        ),
      );
      await busy;
      await s.tick(8999);
      await s.arm();
      expect(s.client.waits, hasLength(6));
      await s.tick(1);
      final renewal = s.arm();
      expect(s.client.waits, hasLength(7));
      await s.tick(90);
      s.client.waits.last.complete(null);
      await renewal;
      await s.tick(49);
      expect(s.wakes, 0);
      await s.tick(1);
      expect(s.samples.single!.changed, isFalse);
      expect(s.samples.single!.early, isFalse);
      s.monitor.stop();
    },
  );
}
