part of 'main.dart';

/// First appearance in an active chat's actual ListView data, independently
/// of lazy tile construction, layout, viewport visibility and acknowledgments.
///
/// Collect files/lab/ui_source.jsonl with the lab package's run-as context.
/// Each line contains only type=ui_source, envelope_id, logical_message_id,
/// direction, mono_session, ui_source_ms and ui_source_mono_ms. Join to the
/// stored event by device, envelope and session. Do not infer missing frames.
@visibleForTesting
final class PrivateLabUiSource {
  final _seen = <String>{};
  static final _logical = RegExp(r'^[0-9a-f]{32}$');
  static final _envelope = RegExp(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
  );

  void observe({
    required bool Function() active,
    required PrivateLabClock clock,
    required String account,
    required String peer,
    required List<AndroidMessageRecord> messages,
    required Map<String, Map<String, Object?>> stored,
    required void Function(String lines) append,
  }) {
    if (stored.isEmpty || messages.isEmpty || !active()) return;
    final stamp = clock.stamp('ui_source');
    final accounts = [account, peer]..sort();
    final conversation = 'account:${accounts.join(':')}';
    final matches = <Map<String, Object?>>[];
    for (final message in messages) {
      final row = stored[message.envelopeId];
      if (row == null ||
          message.peerKeyId != peer ||
          message.conversationId != conversation ||
          !message.text.startsWith('LAB') ||
          message.text != row['text'] ||
          message.direction != row['direction'] ||
          (message.direction != 'incoming' && !message.isOutgoing)) {
        continue;
      }
      final envelope = row['envelope_id'];
      final logical = row['logical_message_id'];
      final sender = message.isOutgoing ? account : peer;
      final committed = row['stored_mono_ms'];
      if (envelope is! String ||
          _seen.contains(envelope) ||
          !_envelope.hasMatch(envelope) ||
          logical is! String ||
          !_logical.hasMatch(logical) ||
          message.envelopeId != '$sender:$logical' ||
          row['mono_session'] != stamp['mono_session'] ||
          committed is! int ||
          committed < 0 ||
          committed > (stamp['ui_source_mono_ms'] as int)) {
        continue;
      }
      // The local composite ID embeds the sender account. Only export the
      // opaque wire IDs and fixed clock fields, never spread the inbox row.
      matches.add({
        'type': 'ui_source',
        'envelope_id': envelope,
        'logical_message_id': logical,
        'direction': message.direction,
        ...stamp,
      });
    }
    if (matches.isEmpty) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      // Discard a superseded view. Keep the original build-time stamp even
      // though the append runs after the frame's normal tile observations.
      if (!active()) return;
      final fresh = [
        for (final row in matches)
          if (_seen.add(row['envelope_id'] as String)) row,
      ];
      if (fresh.isEmpty) return;
      scheduleMicrotask(() {
        try {
          append('${fresh.map(jsonEncode).join('\n')}\n');
        } on FileSystemException {
          // Leave an explicit gap. Never replace the first observation with
          // a newer timestamp from a subsequent frame.
        }
      });
    });
  }
}
