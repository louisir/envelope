//! Request-local control reads for a contiguous prefix of one mailbox page.
//! The caller keeps its original read barrier, cursor and staged scan. A group
//! either returns a verified item for every row in order, or advances nothing.
use super::*;
use crate::storage::v2::StoredObject;

pub(crate) const PULL_GROUP: usize = 8;
const SMALL_CIPHERTEXT: u64 = 64 * 1024;

struct Candidate {
    record: business::MailRecord,
    inbox: String,
    operation: String,
    object: String,
}

fn candidates(
    rows: &[StoredObject],
    actor: &str,
    now: u64,
    mut available: usize,
) -> Option<Vec<Candidate>> {
    if !(2..=PULL_GROUP).contains(&rows.len()) {
        return None;
    }
    let mut group: Vec<Candidate> = Vec::with_capacity(rows.len());
    for row in rows {
        // Lookahead must not turn a malformed row beyond a page boundary
        // into a new error. Leave all unusual rows to the ordered reader.
        let record: business::MailRecord = serde_json::from_slice(&row.value).ok()?;
        let binding = &record.binding;
        if row.kind != "mailbox" || row.version != 1 || row.terminal
            || record.result.is_some() || record.expired || record.expiry_operation_id.is_some()
            || !(1..=SMALL_CIPHERTEXT).contains(&record.byte_len)
            || binding.recipient_key_id != actor || binding.not_after.0 <= now
            || business::mail_key(binding).ok()? != row.key
        {
            return None;
        }
        // Conservative base64 upper bound. Charge actual bytes only on success.
        available = available.checked_sub(record.byte_len.div_ceil(3) as usize * 4)?;
        let inbox = format!("result_inbox/{}", row.key);
        let operation = operation_key(&binding.sender_key_id, &binding.operation_id);
        if group.iter().any(|g| g.inbox == inbox || g.operation == operation) {
            return None;
        }
        group.push(Candidate { record, inbox, operation, object: format!("objects/{}", row.key) });
    }
    Some(group)
}

impl Candidate {
    fn still_pending(&self, snapshot: &ControlSnapshot, now: u64) -> bool {
        // The operation proof alone cannot show that the object has not
        // advanced. Check all three keys at one linearizable revision.
        if self.record.binding.not_after.0 <= now || snapshot.entries.contains_key(&self.inbox) {
            return false;
        }
        let Some(object) = snapshot.entries.get(&self.object)
            .and_then(|e| serde_json::from_slice::<ObjectGuard>(&e.value).ok())
        else { return false };
        let Some(guard) = snapshot.entries.get(&self.operation)
            .and_then(|e| serde_json::from_slice::<OperationGuard>(&e.value).ok())
        else { return false };
        object.kind == "mailbox" && object.version == 1 && !object.terminal
            && guard.staged.is_none() && guard.attempt_id == self.record.attempt_id
            && guard.decided.is_some_and(|d| d.index <= snapshot.head_index
                && d.attempt_id == self.record.attempt_id && d.logical_hash == guard.logical_hash)
    }
}

impl Coordinator {
    pub(in crate::ha) async fn try_pull_group(
        &self,
        session: &LeaderSession,
        actor: &str,
        rows: &[StoredObject],
        available: usize,
    ) -> Result<Option<Vec<MailboxItemV2>>> {
        let Some(group) = candidates(rows, actor, now_ms(), available) else { return Ok(None) };
        let mut keys: Vec<_> = group.iter().map(|g| g.inbox.as_str()).collect();
        let results = self.control.snapshot(&keys).await?;
        self.control.validate_session_snapshot(session, &results, true)?;
        if group.iter().any(|g| results.entries.contains_key(&g.inbox)) {
            return Ok(None);
        }
        let mut bodies = Vec::with_capacity(group.len());
        let mut remaining = available;
        for g in &group {
            let binding = &g.record.binding;
            // Keep the detached signed proof and current formal record checks.
            if self.result_at(binding, &results).await?.is_some() {
                return Ok(None);
            }
            let Some(prepared) = self.store.prepared_operation(&g.record.attempt_id).await? else {
                return Ok(None);
            };
            let submitted = g.record.prepared_body(&prepared)?;
            let len = submitted.envelope_b64.len();
            if len > remaining || len > g.record.byte_len.div_ceil(3) as usize * 4 {
                return Ok(None);
            }
            remaining -= len;
            bodies.push(submitted.envelope_b64);
        }

        // Recheck the inbox even if the local object still has version one.
        // A quorum-persisted terminal result may predate local replication.
        keys.extend(group.iter().flat_map(|g| [g.operation.as_str(), g.object.as_str()]));
        let proofs = self.control.snapshot(&keys).await?;
        self.control.validate_session_snapshot(session, &proofs, true)?;
        let now = now_ms();
        if !group.iter().all(|g| g.still_pending(&proofs, now)) {
            return Ok(None);
        }
        let mut items = Vec::with_capacity(group.len());
        for (g, envelope_b64) in group.into_iter().zip(bodies) {
            let binding = g.record.binding;
            // Use exactly the single-row receipt implementation, including
            // fresh local expiry checks and authenticated historical proofs.
            let receipt = self.receipt_at(&binding, &proofs).await?;
            if receipt.storage_state != StorageState::Replicated || receipt.delivery_state != DeliveryState::Pending {
                return Ok(None);
            }
            items.push(MailboxItemV2 { binding, envelope_b64, receipt });
        }
        let now = now_ms();
        if items.iter().any(|item| item.binding.not_after.0 <= now) {
            return Ok(None);
        }
        Ok(Some(items))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(i: u8) -> StoredObject {
        let binding = EnvelopeBinding {
            operation_id: format!("op-{i}"),
            sender_key_id: "sender".into(),
            recipient_key_id: "receiver".into(),
            envelope_id: format!("envelope-{i}"),
            envelope_sha256: digest(&[i; 60]),
            not_after: 1000.into(),
        };
        let key = business::mail_key(&binding).unwrap();
        let record = business::MailRecord {
            binding, attempt_id: format!("attempt-{i}"), created_at: 1.into(),
            byte_len: 60, result: None, expired: false, expiry_operation_id: None,
        };
        StoredObject {
            key, kind: "mailbox".into(), version: 1, terminal: false,
            value: serde_json::to_vec(&record).unwrap(),
        }
    }

    #[test]
    fn relay_replay_rejects_a_valid_prepare_from_another_mailbox() -> Result<()> {
        let sender = envelope_core::Identity::generate("sender");
        let mut record: business::MailRecord = serde_json::from_slice(&row(1).value)?;
        record.binding.sender_key_id = sender.public.key_id.clone();
        let mut body = StoreEnvelopeBody {
            binding: record.binding.clone(), sender_contact: sender.public, created_at: record.created_at,
            envelope_b64: envelope_core::encode_bytes(&[1; 60]),
        };
        let mut attempt = PreparedOperation {
            cluster_id: "test".into(), control_generation: 1, config_epoch: 1, leader_term: 1,
            attempt_id: record.attempt_id.clone(), actor_id: record.binding.sender_key_id.clone(),
            operation_id: record.binding.operation_id.clone(), logical_hash: record.binding.logical_hash()?,
            authorization: vec![], request_body: serde_json::to_vec(&body)?, changes: vec![],
        };
        assert_eq!(record.prepared_body(&attempt)?.envelope_b64, body.envelope_b64);
        attempt.attempt_id = "unrelated".into();
        assert!(record.prepared_body(&attempt).is_err());
        attempt.attempt_id = record.attempt_id.clone();
        body.binding.recipient_key_id = "other".into();
        attempt.logical_hash = body.binding.logical_hash()?;
        attempt.request_body = serde_json::to_vec(&body)?;
        assert!(record.prepared_body(&attempt).is_err());
        Ok(())
    }

    #[test]
    fn only_small_distinct_pending_rows_in_one_budget_can_share_reads() {
        let rows = (0..=PULL_GROUP as u8).map(row).collect::<Vec<_>>();
        let batch = &rows[..PULL_GROUP];
        let bytes = PULL_GROUP * 80;
        assert!(candidates(batch, "receiver", 999, bytes).is_some());
        assert!(candidates(batch, "receiver", 999, bytes - 1).is_none());
        assert!(candidates(batch, "other", 999, bytes).is_none());
        assert!(candidates(batch, "receiver", 1000, bytes).is_none());
        assert!(candidates(&rows, "receiver", 999, usize::MAX).is_none());
        assert!(candidates(&rows[..1], "receiver", 999, bytes).is_none());
        assert!(candidates(&[row(1), row(1)], "receiver", 999, bytes).is_none());
        let mut altered = row(2);
        for change in [
            StoredObject { terminal: true, ..row(2) },
            StoredObject { version: 2, ..row(2) },
            StoredObject { value: b"not json".to_vec(), ..row(2) },
            StoredObject { key: row(3).key, ..row(2) },
        ] {
            assert!(candidates(&[row(1), change], "receiver", 999, bytes).is_none());
        }
        let record: business::MailRecord = serde_json::from_slice(&altered.value).unwrap();
        for changed in [
            business::MailRecord { byte_len: SMALL_CIPHERTEXT + 1, ..record.clone() },
            business::MailRecord { expired: true, ..record.clone() },
            business::MailRecord { expiry_operation_id: Some("expiry".into()), ..record.clone() },
            business::MailRecord { binding: EnvelopeBinding { operation_id: "op-1".into(), ..record.binding.clone() }, ..record },
        ] {
            altered.value = serde_json::to_vec(&changed).unwrap();
            assert!(candidates(&[row(1), altered.clone()], "receiver", 999, usize::MAX).is_none());
        }
    }
}
