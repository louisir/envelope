//! Volatile hints only. A hint never acknowledges, authorizes or contains mail.
//! Reconnect with the last token from *before* the sync. A concurrent write
//! therefore turns the next wait into an immediate response, even between calls.
use anyhow::{Result, ensure};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    sync::Mutex,
    time::{Duration, Instant},
};
use tokio::sync::watch;

const MAX_MAILBOXES: usize = 4096;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct WaitBody {
    revision: String,
    wait_ms: u64,
}

struct Slot {
    sender: watch::Sender<String>,
    used: Instant,
}

pub(super) struct WakeRegistry {
    // A different opaque namespace on each server start. Neither global write
    // volume nor another mailbox's activity should be visible on this endpoint.
    seed: String,
    state: Mutex<(u64, HashMap<String, Slot>)>,
}

impl WakeRegistry {
    pub fn new() -> Self {
        Self {
            seed: super::coordinator::random_token(),
            state: Mutex::default(),
        }
    }

    fn token(&self, sequence: &mut u64) -> String {
        *sequence = sequence.wrapping_add(1);
        hex::encode(
            Sha256::new()
                .chain_update(&self.seed)
                .chain_update(sequence.to_be_bytes())
                .finalize(),
        )
    }

    pub fn notify(&self, actor: &str) {
        let mut guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let (sequence, slots) = &mut *guard;
        // No registry growth from sends to devices that never listen.
        if let Some(slot) = slots.get(actor) {
            slot.sender.send_replace(self.token(sequence));
        }
    }

    fn subscribe(&self, actor: &str) -> Result<watch::Receiver<String>> {
        let mut guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let (sequence, slots) = &mut *guard;
        if slots.len() >= MAX_MAILBOXES && !slots.contains_key(actor) {
            let oldest = slots
                .iter()
                .filter(|(_, slot)| slot.sender.receiver_count() == 0)
                .min_by_key(|(_, slot)| slot.used)
                .map(|(key, _)| key.clone());
            let Some(key) = oldest else {
                anyhow::bail!("RATE_LIMITED: mailbox waits")
            };
            slots.remove(&key);
        }
        let slot = slots.entry(actor.to_owned()).or_insert_with(|| Slot {
            sender: watch::channel(self.token(sequence)).0,
            used: Instant::now(),
        });
        slot.used = Instant::now();
        ensure!(
            slot.sender.receiver_count() < 2,
            "RATE_LIMITED: concurrent device waits"
        );
        Ok(slot.sender.subscribe())
    }

    pub async fn wait(&self, actor: &str, body: WaitBody) -> Result<(String, bool)> {
        ensure!(
            (1..=4500).contains(&body.wait_ms)
                && (body.revision.is_empty()
                    || (body.revision.len() == 64
                        && body.revision.bytes().all(|v| v.is_ascii_hexdigit()))),
            "AUTH_FAILED: invalid mailbox wait"
        );
        let mut receiver = self.subscribe(actor)?;
        if *receiver.borrow_and_update() == body.revision {
            let _ =
                tokio::time::timeout(Duration::from_millis(body.wait_ms), receiver.changed()).await;
        }
        let revision = receiver.borrow().clone();
        let changed = revision != body.revision;
        Ok((revision, changed))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn wait(revision: &str, wait_ms: u64) -> WaitBody {
        WaitBody {
            revision: revision.into(),
            wait_ms,
        }
    }

    #[tokio::test]
    async fn idle_gap_restart_and_recipient_isolation() -> Result<()> {
        let registry = WakeRegistry::new();
        let (token, first) = registry.wait("a", wait("", 10)).await?;
        assert!(first);
        registry.notify("b");
        assert_eq!(
            registry.wait("a", wait(&token, 5)).await?,
            (token.clone(), false)
        );
        registry.notify("a"); // between sync completion and re-subscription
        let (next, changed) = registry.wait("a", wait(&token, 4500)).await?;
        assert!(changed && next != token);
        assert!(WakeRegistry::new().wait("a", wait(&next, 4500)).await?.1);
        assert!(registry.wait("a", wait("invalid", 1)).await.is_err());
        assert!(registry.wait("a", wait("", 4501)).await.is_err());
        Ok(())
    }

    #[tokio::test]
    async fn active_wait_is_bounded_and_wakes_only_its_device() -> Result<()> {
        let registry = WakeRegistry::new();
        let mut a = registry.subscribe("a")?;
        let b = registry.subscribe("b")?;
        let extra = registry.subscribe("a")?;
        assert!(registry.subscribe("a").is_err());
        registry.notify("a");
        assert!(a.has_changed()? && extra.has_changed()? && !b.has_changed()?);
        a.changed().await?;
        drop(extra);
        assert!(registry.subscribe("a").is_ok());
        Ok(())
    }
}
