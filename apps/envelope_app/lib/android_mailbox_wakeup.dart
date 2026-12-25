import 'dart:async';

import 'android_relay_ha_client.dart';

typedef AndroidWakeTiming = ({
  bool changed,
  bool initial,
  bool early,
  int waitMs,
  int timerMs,
  int gatedMs,
});

/// A hint is never mailbox evidence. Only a normal signed sync reads messages.
/// Re-arm after that sync finishes so bursts coalesce and at most one wait is
/// outstanding. The foreground timer still runs when a server lacks /wait.
class AndroidMailboxWakeup {
  AndroidMailboxWakeup(
    this.onWake, {
    this.canWake,
    this.onDispatch,
    this.stopwatch = Stopwatch.new,
  });

  final void Function() onWake;
  final bool Function()? canWake;
  final void Function(AndroidWakeTiming?)? onDispatch;
  final Stopwatch Function() stopwatch;
  static const _coalesce = Duration(milliseconds: 50);
  AndroidWakeTiming Function()? _pendingTiming;
  AndroidRelayHaClient? _client;
  String? _actorId;
  var _generation = 0;
  var _waiting = false;
  var _pending = false;
  var _renewalRequested = false;
  var _revision = '';
  Timer? _timer;

  // A foreground action may already own the identity and chat store. The
  // caller flushes again when that action or the previous sync releases it.
  void signal() {
    _pending = true;
    flush();
  }

  void flush() {
    if (!_pending || canWake?.call() == false) return;
    _pending = false;
    final timing = _pendingTiming;
    _pendingTiming = null;
    onDispatch?.call(timing?.call());
    onWake();
  }

  void stop() {
    _generation++;
    _timer?.cancel();
    _timer = null;
    _client?.cancelMailboxWait();
    _client = null;
    _actorId = null;
    _revision = '';
    _waiting = false;
    _pending = false;
    _pendingTiming = null;
    _renewalRequested = false;
  }

  Future<void> arm({
    required AndroidRelayHaClient client,
    required String actorId,
    required String identityJson,
  }) async {
    if (!identical(client, _client) || actorId != _actorId) {
      if (_client != null) stop();
      _client = client;
      _actorId = actorId;
    }
    if (_waiting || _timer != null) return;
    final generation = _generation;
    _waiting = true;
    try {
      while (generation == _generation) {
        final elapsed = stopwatch()..start();
        final initial = _revision.isEmpty;
        final hint = await client.waitForMailbox(
          actorId: actorId,
          identityJson: identityJson,
          revision: _revision,
        );
        if (generation != _generation) return;
        if (hint == null) {
          // A five-second lease can expire while the normal sync is still
          // importing data. If that happens right across a timer tick, waiting
          // for the next tick would create a second blind interval. Ask the
          // normal sync to renew once, never retry a stale endpoint in a loop.
          if (client.activeBaseUri != null && !_renewalRequested) {
            _renewalRequested = true;
            _scheduleSync(elapsed.elapsed);
          }
          return;
        }
        _renewalRequested = false;
        _revision = hint.revision;
        // The first response is immediate. Pull again to cover any mail that
        // raced the initial pull, then wait from the pre-sync revision.
        if (hint.changed) {
          _scheduleSync(elapsed.elapsed, changed: true, initial: initial);
          return;
        }
        // Keep listening across idle periods while the signed leader status
        // is fresh. Never spin if a server answers quiet polls immediately.
        if (elapsed.elapsed < const Duration(seconds: 4)) return;
      }
    } catch (error) {
      if (generation != _generation) return;
      client.cancelMailboxWait();
      // An older server can reply with a plain 404, a malformed document or
      // AUTH_FAILED. Keep normal signed sync and retry the extension later.
      var delay = const Duration(minutes: 1);
      if (error is RelayHaException && error.code == 'RATE_LIMITED') {
        // Only /wait shares this cooldown. Regular pull remains available.
        delay = error.retryAfter ?? const Duration(seconds: 30);
      } else if (error is RelayHaException && error.permitsFailover) {
        delay = const Duration(seconds: 1);
      }
      _timer = Timer(delay, () => _timer = null);
    } finally {
      if (generation == _generation) _waiting = false;
    }
  }

  void _scheduleSync(
    Duration waited, {
    bool changed = false,
    bool initial = false,
  }) {
    // Do not add another coalescing interval to a changed established wait.
    // Keep a cancellable event turn even then. Initial reads, lease renewals
    // and rapid replies must still coalesce rather than create a tight loop.
    final early = changed && !initial && waited >= _coalesce;
    final elapsed = onDispatch == null ? null : (stopwatch()..start());
    _timer = Timer(early ? Duration.zero : _coalesce, () {
      _timer = null;
      if (!_pending && elapsed != null) {
        // Attribute a wake only to the first signal that actually queued it.
        final fired = elapsed.elapsed;
        _pendingTiming = () => (
          changed: changed,
          initial: initial,
          early: early,
          waitMs: waited.inMilliseconds,
          timerMs: fired.inMilliseconds,
          gatedMs: (elapsed.elapsed - fired).inMilliseconds,
        );
      }
      signal();
    });
  }
}
