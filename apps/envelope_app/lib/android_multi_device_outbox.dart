import 'dart:math';

import 'android_db_store.dart';
import 'android_relay_ha_client.dart';

typedef _Row = Map<String, Object?>;

/// Operation IDs are unique per sender. Freeze each round's membership so
/// terminal rows disappearing ahead of us cannot shift the next page, and
/// continuous arrivals cannot prevent a wrap. Never cache ciphertext or state.
class _Rotation {
  final _remaining = <String>{};

  List<_Row> page(Map<String, _Row> live, int limit) {
    _remaining.removeWhere((id) => !live.containsKey(id));
    if (_remaining.isEmpty) _remaining.addAll(live.keys);
    final ids = _remaining.take(limit).toList();
    _remaining.removeAll(ids);
    return [for (final id in ids) live[id]!];
  }
}

/// One pair of cursors per active account. Unread messages and late expiry
/// proofs may remain pollable for days. Neither they nor retries can monopolize
/// the single 100-binding status request when both queues have work.
class AndroidMultiDeviceOutbox {
  final _retries = _Rotation();
  final _receipts = _Rotation();
  bool _yielded = false;

  Future<bool> sync({
    required AndroidDbStore db,
    required String senderKeyId,
    required Future<void> Function(List<String> ids) checkStatus,
    required Future<void> Function(Map<String, Object?> row) submit,
    required void Function(String envelopeId, RelayHaException error) report,
    required Future<bool> Function(String deviceKeyId) authorizeRetry,
    String? justStagedLogicalId,
    int Function()? clock,
    bool Function()? deferForForeground,
  }) async {
    final now = clock ?? () => DateTime.now().millisecondsSinceEpoch;
    final List<Map<String, Object?>> batch;
    if (justStagedLogicalId != null) {
      // The newly sealed intent has never been submitted. A status RPC would
      // delay the first send and a busy retry queue could hide it for minutes.
      // Leave the rotation cursor untouched for the next regular retry pass.
      batch = (await db.relayHa.outgoingForLogicalMessage(justStagedLogicalId))
          .where((row) => row['sender_key_id'] == senderKeyId)
          .toList();
    } else {
      final rows = await db.relayHa.pendingOutgoing(
        includeBodies: false,
        includeExpired: true,
      );
      final retries = <String, _Row>{};
      final receipts = <String, _Row>{};
      for (final row in rows) {
        if (row['sender_key_id'] != senderKeyId) continue;
        final queue = row['storage_state'] == 'replicated' ? receipts : retries;
        queue[row['operation_id'] as String] = row;
      }
      // Only before dispatch, never interrupt verification or a retry. The
      // caller queues another normal sync before returning true. Even under
      // continuous foreground traffic the next pass must make progress.
      if (!_yielded &&
          retries.isEmpty &&
          receipts.isNotEmpty &&
          deferForForeground?.call() == true) {
        _yielded = true;
        return false;
      }
      _yielded = false;
      final retryPage = _retries.page(retries, max(50, 100 - receipts.length));
      batch = [
        ...retryPage,
        ..._receipts.page(receipts, 100 - retryPage.length),
      ];
      if (batch.isEmpty) return false;
      await checkStatus([
        for (final row in batch) row['envelope_id'] as String,
      ]);
    }
    Future<void> sendOne(Map<String, Object?> prior) async {
      final id = prior['envelope_id'] as String;
      final fresh = justStagedLogicalId == null
          ? null
          : await db.relayHa.freshOutgoing(prior);
      final row = justStagedLogicalId != null
          ? fresh?.row
          : await db.relayHa.outgoing(
              senderKeyId: senderKeyId,
              recipientKeyId: prior['recipient_key_id'] as String,
              envelopeId: id,
            );
      if (row == null ||
          !const ['pending', 'deferred'].contains(row['delivery_state']) ||
          row['storage_state'] == 'replicated' ||
          (row['not_after'] as int) <= now()) {
        return;
      }
      final retry = fresh == null
          ? await db.relayHa.outgoingRetry(row)
          : fresh.retry();
      if (retry?['blocked'] == true ||
          ((retry?['next_attempt_at'] as int?) ?? 0) > now()) {
        return;
      }
      if (justStagedLogicalId == null) {
        RelayHaException? failure;
        try {
          if (!await authorizeRetry(row['recipient_key_id'] as String)) {
            failure = const RelayHaException('INACTIVE_RECIPIENT');
          }
        } on RelayHaException catch (error) {
          failure = error;
        }
        // A receipt or a concurrent send can commit during directory lookup.
        // Re-read the exact child, including the retry gate, before any action.
        final checked = await db.relayHa.freshOutgoing(row);
        if (checked == null ||
            !const ['pending', 'deferred'].contains(checked.row['delivery_state']) ||
            checked.row['storage_state'] == 'replicated' ||
            (checked.row['not_after'] as int) <= now()) {
          return;
        }
        for (final key in const [
          'operation_id', 'logical_message_id', 'cluster_id', 'envelope_sha256',
          'created_at', 'not_after', 'envelope_b64',
        ]) {
          if (checked.row[key] != row[key]) {
            throw StateError('Pending device envelope changed during retry');
          }
        }
        final later = checked.retry();
        if (later?['blocked'] == true ||
            ((later?['next_attempt_at'] as int?) ?? 0) > now()) {
          return;
        }
        if (failure != null) {
          // Absence is not a signed terminal result. Keep the child and keep
          // polling for a receipt from before revocation, with bounded backoff.
          await db.relayHa.recordOutgoingFailure(
            row,
            code: failure.code,
            retryable: true,
            retryAfter: failure.retryAfter,
            now: now(),
          );
          report(id, failure);
          if (failure.code == 'RATE_LIMITED' || failure.permitsFailover) {
            throw failure;
          }
          return;
        }
      }
      try {
        await submit(row);
      } on RelayHaException catch (error) {
        // submitEnvelope persists per-envelope failure and backoff. A revoked
        // target must not stop other targets or the local mailbox pull.
        report(id, error);
        if (error.code == 'RATE_LIMITED' || error.permitsFailover) rethrow;
      }
    }

    // Parallelize only newly sealed copies of the same logical message.
    // A failed wave stops the next one. Persisted retries stay sequential.
    if (justStagedLogicalId == null) {
      for (final prior in batch) {
        // Status (including late delivery and expiry) was checked above.
        // Replication is monotonic. No possible response can make this body
        // eligible for submission again, so avoid loading it across SQLite.
        if (prior['storage_state'] != 'replicated') await sendOne(prior);
      }
    } else {
      for (var start = 0; start < batch.length; start += 3) {
        await Future.wait(batch.skip(start).take(3).map(sendOne));
      }
    }
    return batch.isNotEmpty;
  }
}
