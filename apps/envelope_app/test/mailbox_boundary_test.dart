import 'package:envelope_app/android_mailbox_reliability.dart';
import 'package:flutter_test/flutter_test.dart';

const now = 1800000000000;
const cutoff = now - 7 * Duration.millisecondsPerDay;
const mib = 1024 * 1024;

// Exercise the stored metadata policy independently of transport framing.
AndroidDeferredMailboxEnvelopeRecord pending(int i, int size, {int at = now}) =>
    AndroidDeferredMailboxEnvelopeRecord(
      envelopeId: i.toString().padLeft(4, '0'),
      senderKeyId: 'sender',
      envelopeBase64: 'AQID',
      reasonCode: 'missing_prerequisite',
      reasonDetail: 'waiting',
      envelopeSizeBytes: size,
      firstDeferredAtUnixMs: at,
      lastAttemptAtUnixMs: now,
    );

AndroidMailboxQuarantineRecord rejected(int i, {int at = now}) =>
    AndroidMailboxQuarantineRecord(
      envelopeId: 'q${i.toString().padLeft(4, '0')}',
      senderKeyId: 'sender',
      reasonCode: 'invalid_payload',
      reasonDetail: 'metadata',
      envelopeSha256: '00',
      envelopeSizeBytes: 4,
      quarantinedAtUnixMs: at,
    );

void main() {
  for (final delta in [-1, 0, 1]) {
    test('count limits at offset $delta with equal timestamps', () {
      final state = normalizeAndroidMailboxReliability(
        quarantine: List.generate(1000 + delta, rejected).reversed,
        deferred: const [],
        nowUnixMs: now,
      );
      final queue = normalizeAndroidMailboxReliability(
        quarantine: const [],
        deferred: List.generate(256 + delta, (i) => pending(i, 4)).reversed,
        nowUnixMs: now,
      );
      expect(state.quarantine.length, delta > 0 ? 1000 : 1000 + delta);
      expect(state.quarantine.last.envelopeId, delta > 0 ? 'q0001' : 'q0000');
      expect(queue.deferred.length, delta > 0 ? 256 : 256 + delta);
      expect(queue.deferred.first.envelopeId, delta > 0 ? '0001' : '0000');
      expect(queue.quarantine.length, delta > 0 ? 1 : 0);
    });

    test('individual and total size limits at offset $delta', () {
      final single = normalizeAndroidMailboxReliability(
        quarantine: const [],
        deferred: [pending(0, 12 * mib + delta)],
        nowUnixMs: now,
      );
      final total = normalizeAndroidMailboxReliability(
        quarantine: const [],
        deferred: [
          for (var i = 0; i < 5; i++) pending(i, 12 * mib),
          pending(5, 4 * mib + delta),
        ],
        nowUnixMs: now,
      );
      expect(single.deferred.length, delta > 0 ? 0 : 1);
      expect(total.deferred.length, delta > 0 ? 5 : 6);
      if (delta > 0) {
        expect(single.quarantine.single.reasonCode, 'deferred_metadata_invalid');
        expect(total.quarantine.single.reasonCode, 'deferred_capacity_evicted');
        expect(total.quarantine.single.envelopeId, '0000');
        expect(total.quarantine.single.toJson(), isNot(contains('envelope_b64')));
      }
    });

    test('retention at seven days plus $delta milliseconds', () {
      final state = normalizeAndroidMailboxReliability(
        quarantine: [rejected(1, at: cutoff - delta)],
        deferred: [pending(1, 4, at: cutoff - delta)],
        nowUnixMs: now,
      );
      expect(state.deferred.length, delta > 0 ? 0 : 1);
      expect(state.quarantine.single.envelopeId, delta > 0 ? '0001' : 'q0001');
      if (delta > 0) {
        expect(state.quarantine.single.reasonCode, 'deferred_expired');
      }
    });
  }
}

