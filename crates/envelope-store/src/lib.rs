use envelope_core::{Contact, DecryptedOpaquePayload, EncryptedOpaquePayload, Identity};
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};
use thiserror::Error;

const STORE_FILE: &str = "store.json";
const STORE_VERSION: u16 = 1;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StoreState {
    pub version: u16,
    pub identity: Identity,
    pub contacts: Vec<Contact>,
    #[serde(default)]
    pub next_message_counter: u64,
    pub received_envelopes: Vec<ReceivedEnvelope>,
    #[serde(default)]
    pub sent_envelopes: Vec<SentEnvelope>,
    pub messages: Vec<StoredMessage>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReceivedEnvelope {
    pub envelope_id: String,
    #[serde(default)]
    pub envelope_sha256: Option<String>,
    pub sender_key_id: String,
    pub message_counter: u64,
    pub imported_at_unix_ms: u128,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SentEnvelope {
    pub envelope_id: String,
    pub recipient_key_id: String,
    pub message_counter: u64,
    pub sent_at_unix_ms: u128,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StoredMessage {
    pub envelope_id: String,
    pub conversation_id: String,
    pub sender_key_id: String,
    pub sender_display_name: String,
    pub recipient_key_id: String,
    pub created_at_unix_ms: u128,
    pub imported_at_unix_ms: u128,
    pub message_counter: u64,
    pub payload_type: String,
    pub text: String,
    #[serde(default = "default_incoming_direction")]
    pub direction: MessageDirection,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum MessageDirection {
    #[default]
    Incoming,
    Outgoing,
}

#[derive(Debug, Clone)]
pub enum ImportOutcome {
    Imported(StoredMessage),
    Duplicate {
        envelope_id: String,
    },
    Replay {
        sender_key_id: String,
        message_counter: u64,
    },
}

#[derive(Debug, Clone)]
pub struct OutboundMessage {
    pub recipient: Contact,
    pub envelope: EncryptedOpaquePayload,
    pub message: StoredMessage,
}

#[derive(Debug)]
pub struct LocalStore {
    dir: PathBuf,
    state: StoreState,
}

#[derive(Debug, Error)]
pub enum StoreError {
    #[error("store already exists at {0}")]
    AlreadyExists(PathBuf),
    #[error("store does not exist at {0}")]
    Missing(PathBuf),
    #[error("unknown sender key id {0}")]
    UnknownSender(String),
    #[error("unknown recipient {0}")]
    UnknownRecipient(String),
    #[error("store changed or contains invalid state: {0}")]
    InvalidState(String),
    #[error("opaque envelope could not be decrypted with any known contact: {0}")]
    NoDecryptingContact(String),
    #[error("invalid opaque envelope: {0}")]
    InvalidEnvelope(String),
    #[error("io error: {0}")]
    Io(#[from] std::io::Error),
    #[error("json error: {0}")]
    Json(#[from] serde_json::Error),
    #[error("crypto error: {0}")]
    Crypto(#[from] anyhow::Error),
    #[error("system time is before unix epoch")]
    InvalidSystemTime,
}

pub type Result<T> = std::result::Result<T, StoreError>;

impl StoreState {
    // A duplicate acknowledgement is only valid for an import whose message and
    // replay index were committed together. Neither half alone proves delivery.
    fn validate_inbox(&self) -> Result<()> {
        let mut by_id = HashMap::new();
        let mut counters = HashSet::new();
        for received in &self.received_envelopes {
            if received.envelope_id.trim().is_empty()
                || by_id.insert(&received.envelope_id, received).is_some()
                || !counters.insert((&received.sender_key_id, received.message_counter))
            {
                return Err(StoreError::InvalidState(
                    "invalid received envelope index".into(),
                ));
            }
        }
        for message in &self.messages {
            if !matches!(message.direction, MessageDirection::Incoming) {
                continue;
            }
            let received = by_id.remove(&message.envelope_id);
            if message.recipient_key_id != self.identity.public.key_id
                || !received.is_some_and(|item| {
                    item.sender_key_id == message.sender_key_id
                        && item.message_counter == message.message_counter
                })
            {
                return Err(StoreError::InvalidState(
                    "incoming message index mismatch".into(),
                ));
            }
        }
        if !by_id.is_empty() {
            return Err(StoreError::InvalidState("missing received message".into()));
        }
        Ok(())
    }
}

impl LocalStore {
    pub fn init(dir: impl AsRef<Path>, display_name: impl Into<String>) -> Result<Self> {
        Self::init_with_identity(dir, Identity::generate(display_name))
    }

    pub fn init_with_identity(dir: impl AsRef<Path>, identity: Identity) -> Result<Self> {
        identity.validate()?;
        let dir = std::path::absolute(dir)?;
        let path = store_path(&dir);
        fs::create_dir_all(&dir)?;
        let _lock = lock_store(&dir)?;
        if path.try_exists()? {
            return Err(StoreError::AlreadyExists(path));
        }

        let state = StoreState {
            version: STORE_VERSION,
            identity,
            contacts: Vec::new(),
            next_message_counter: 1,
            received_envelopes: Vec::new(),
            sent_envelopes: Vec::new(),
            messages: Vec::new(),
        };
        let store = Self { dir, state };
        store.write_state()?;
        Ok(store)
    }

    pub fn open(dir: impl AsRef<Path>) -> Result<Self> {
        let dir = std::path::absolute(dir)?;
        let path = store_path(&dir);
        if !path.try_exists()? {
            return Err(StoreError::Missing(path));
        }

        let bytes = fs::read(&path)?;
        let state: StoreState = serde_json::from_slice(&bytes)?;
        if state.version != STORE_VERSION {
            return Err(StoreError::InvalidState("unsupported version".into()));
        }
        state.identity.validate()?;
        let mut ids = HashSet::new();
        for contact in &state.contacts {
            contact.validate()?;
            if !ids.insert(&contact.key_id) {
                return Err(StoreError::InvalidState("duplicate contact key".into()));
            }
        }
        state.validate_inbox()?;
        Ok(Self { dir, state })
    }

    pub fn identity(&self) -> &Identity {
        &self.state.identity
    }

    pub fn contact(&self) -> Contact {
        self.state.identity.contact()
    }

    pub fn contacts(&self) -> &[Contact] {
        &self.state.contacts
    }

    pub fn messages(&self) -> &[StoredMessage] {
        &self.state.messages
    }

    pub fn find_contact(&self, query: &str) -> Option<&Contact> {
        if let Some(exact) = self.state.contacts.iter().find(|c| c.key_id == query) {
            return Some(exact);
        }
        let mut names = self
            .state
            .contacts
            .iter()
            .filter(|c| c.display_name.eq_ignore_ascii_case(query));
        let only = names.next()?;
        names.next().is_none().then_some(only)
    }

    pub fn add_contact(&mut self, contact: Contact) -> Result<bool> {
        contact.validate()?;
        self.update(|store| Ok(store.upsert_contact(contact)))
    }

    fn upsert_contact(&mut self, contact: Contact) -> bool {
        let added;
        if let Some(existing) = self
            .state
            .contacts
            .iter_mut()
            .find(|item| item.key_id == contact.key_id)
        {
            *existing = contact;
            added = false;
        } else {
            self.state.contacts.push(contact);
            added = true;
        }
        self.state
            .contacts
            .sort_by(|a, b| a.display_name.cmp(&b.display_name));
        added
    }

    pub fn import_opaque_envelope(&mut self, envelope_bytes: &[u8]) -> Result<ImportOutcome> {
        self.update(|store| store.import_inner(envelope_bytes))
    }

    fn import_inner(&mut self, envelope_bytes: &[u8]) -> Result<ImportOutcome> {
        let (sender, payload) = self.decrypt_from_known_sender(envelope_bytes)?;
        if payload.envelope_id.trim().is_empty() {
            return Err(StoreError::InvalidEnvelope("missing envelope ID".into()));
        }
        let digest = envelope_core::sha256_hex(envelope_bytes);
        if let Some(existing) = self
            .state
            .received_envelopes
            .iter_mut()
            .find(|item| item.envelope_id == payload.envelope_id)
        {
            if existing.sender_key_id != payload.sender_key_id
                || existing.message_counter != payload.message_counter
                || existing
                    .envelope_sha256
                    .as_ref()
                    .is_some_and(|old| old != &digest)
            {
                return Err(StoreError::InvalidEnvelope(
                    "conflicting envelope ID".into(),
                ));
            }
            let text = payload_text(&payload)?;
            if !self.state.messages.iter().any(|message| {
                matches!(message.direction, MessageDirection::Incoming)
                    && message.envelope_id == payload.envelope_id
                    && message.conversation_id == payload.conversation_id
                    && message.sender_key_id == payload.sender_key_id
                    && message.recipient_key_id == payload.recipient_key_id
                    && message.message_counter == payload.message_counter
                    && message.created_at_unix_ms == payload.created_at_unix_ms
                    && message.payload_type == payload.payload_kind
                    && message.text == text
            }) {
                return Err(StoreError::InvalidEnvelope(
                    "conflicting stored message".into(),
                ));
            }
            existing.envelope_sha256 = Some(digest);
            return Ok(ImportOutcome::Duplicate {
                envelope_id: payload.envelope_id,
            });
        }
        if self.state.received_envelopes.iter().any(|item| {
            item.sender_key_id == payload.sender_key_id
                && item.message_counter == payload.message_counter
        }) {
            return Ok(ImportOutcome::Replay {
                sender_key_id: payload.sender_key_id,
                message_counter: payload.message_counter,
            });
        }

        let text = payload_text(&payload)?;
        let imported_at_unix_ms = now_unix_ms()?;
        let message = StoredMessage {
            envelope_id: payload.envelope_id.clone(),
            conversation_id: payload.conversation_id.clone(),
            sender_key_id: payload.sender_key_id.clone(),
            sender_display_name: sender.display_name,
            recipient_key_id: payload.recipient_key_id.clone(),
            created_at_unix_ms: payload.created_at_unix_ms,
            imported_at_unix_ms,
            message_counter: payload.message_counter,
            payload_type: payload.payload_kind,
            text,
            direction: MessageDirection::Incoming,
        };

        self.state.received_envelopes.push(ReceivedEnvelope {
            envelope_id: message.envelope_id.clone(),
            envelope_sha256: Some(digest),
            sender_key_id: message.sender_key_id.clone(),
            message_counter: message.message_counter,
            imported_at_unix_ms,
        });
        self.state.messages.push(message.clone());
        self.state
            .messages
            .sort_by_key(|message| message.created_at_unix_ms);
        Ok(ImportOutcome::Imported(message))
    }

    pub fn create_outbound_text(
        &mut self,
        recipient_query: &str,
        text: &str,
    ) -> Result<OutboundMessage> {
        self.update(|store| store.outbound_inner(recipient_query, text))
    }

    fn outbound_inner(&mut self, recipient_query: &str, text: &str) -> Result<OutboundMessage> {
        let recipient = self
            .find_contact(recipient_query)
            .cloned()
            .ok_or_else(|| StoreError::UnknownRecipient(recipient_query.to_string()))?;
        let previous = self
            .state
            .sent_envelopes
            .iter()
            .map(|sent| sent.message_counter)
            .chain(
                self.state
                    .messages
                    .iter()
                    .filter(|m| matches!(m.direction, MessageDirection::Outgoing))
                    .map(|m| m.message_counter),
            )
            .max()
            .unwrap_or(0);
        let exhausted = || StoreError::InvalidState("message counter exhausted".into());
        let counter = self
            .state
            .next_message_counter
            .max(previous.checked_add(1).ok_or_else(exhausted)?);
        let next_counter = counter.checked_add(1).ok_or_else(exhausted)?;
        let envelope =
            envelope_core::encrypt_opaque_text(&self.state.identity, &recipient, text, counter)?;
        let sent_at_unix_ms = now_unix_ms()?;
        let message = StoredMessage {
            envelope_id: envelope.envelope_id.clone(),
            conversation_id: envelope.conversation_id.clone(),
            sender_key_id: envelope.sender_key_id.clone(),
            sender_display_name: self.state.identity.display_name.clone(),
            recipient_key_id: envelope.recipient_key_id.clone(),
            created_at_unix_ms: envelope.created_at_unix_ms,
            imported_at_unix_ms: sent_at_unix_ms,
            message_counter: envelope.message_counter,
            payload_type: envelope.payload_kind.clone(),
            text: text.to_string(),
            direction: MessageDirection::Outgoing,
        };

        self.state.next_message_counter = next_counter;
        self.state.sent_envelopes.push(SentEnvelope {
            envelope_id: message.envelope_id.clone(),
            recipient_key_id: message.recipient_key_id.clone(),
            message_counter: message.message_counter,
            sent_at_unix_ms,
        });
        self.state.messages.push(message.clone());
        self.state
            .messages
            .sort_by_key(|message| message.created_at_unix_ms);
        Ok(OutboundMessage {
            recipient,
            envelope,
            message,
        })
    }

    fn decrypt_from_known_sender(
        &self,
        envelope_bytes: &[u8],
    ) -> Result<(Contact, DecryptedOpaquePayload)> {
        let mut last_error = None;
        for contact in &self.state.contacts {
            match envelope_core::decrypt_opaque_payload(
                &self.state.identity,
                contact,
                envelope_bytes,
            ) {
                Ok(payload) => return Ok((contact.clone(), payload)),
                Err(error) => last_error = Some(error.to_string()),
            }
        }
        Err(StoreError::NoDecryptingContact(
            last_error.unwrap_or_else(|| "no contacts in store".to_string()),
        ))
    }

    // A long-lived listener and a sending CLI may both have the store open.
    // Read under the same lock as the write and expose changes only after commit.
    fn update<T>(&mut self, mutate: impl FnOnce(&mut Self) -> Result<T>) -> Result<T> {
        let _lock = lock_store(&self.dir)?;
        let mut latest = Self::open(&self.dir)?;
        if latest.identity().public.key_id != self.identity().public.key_id {
            return Err(StoreError::InvalidState("identity replaced".into()));
        }
        let result = mutate(&mut latest)?;
        latest.write_state()?;
        self.state = latest.state;
        Ok(result)
    }

    pub fn save(&self) -> Result<()> {
        let _lock = lock_store(&self.dir)?;
        let current = Self::open(&self.dir)?;
        if serde_json::to_vec(&current.state)? != serde_json::to_vec(&self.state)? {
            return Err(StoreError::InvalidState("stale snapshot".into()));
        }
        self.write_state()
    }

    fn write_state(&self) -> Result<()> {
        let path = store_path(&self.dir);
        let temporary = self.dir.join(format!(
            ".store.{}.{}.tmp",
            std::process::id(),
            now_nanos()?
        ));
        let mut options = OpenOptions::new();
        options.create_new(true).write(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let mut file = options.open(&temporary)?;
        let result = (|| -> Result<()> {
            file.write_all(&serde_json::to_vec_pretty(&self.state)?)?;
            file.sync_all()?;
            drop(file);
            fs::rename(&temporary, path)?;
            #[cfg(unix)]
            File::open(&self.dir)?.sync_all()?;
            Ok(())
        })();
        if result.is_err() {
            let _ = fs::remove_file(&temporary);
        }
        result
    }
}

fn lock_store(dir: &Path) -> Result<File> {
    let lock = OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .read(true)
        .open(dir.join(".store.lock"))?;
    lock.lock()?;
    Ok(lock)
}

fn now_nanos() -> Result<u128> {
    Ok(SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| StoreError::InvalidSystemTime)?
        .as_nanos())
}

pub fn store_path(dir: &Path) -> PathBuf {
    dir.join(STORE_FILE)
}

pub fn parse_opaque_envelope(bytes: &[u8]) -> Result<Vec<u8>> {
    if bytes.len() <= envelope_core::OPAQUE_OFFLINE_ENVELOPE_EPHEMERAL_PUBLIC_BYTES {
        return Err(StoreError::InvalidEnvelope("file is too short".to_string()));
    }
    Ok(bytes.to_vec())
}

fn payload_text(payload: &DecryptedOpaquePayload) -> Result<String> {
    if payload.payload_kind != "file" {
        return Err(StoreError::InvalidEnvelope(format!(
            "unsupported payload kind {}",
            payload.payload_kind
        )));
    }
    if payload.mime != "text/plain; charset=utf-8" {
        return Err(StoreError::InvalidEnvelope(format!(
            "unsupported payload mime {}",
            payload.mime
        )));
    }
    String::from_utf8(payload.payload_bytes.clone())
        .map_err(|_| StoreError::InvalidEnvelope("payload is not utf-8 text".to_string()))
}

fn default_incoming_direction() -> MessageDirection {
    MessageDirection::Incoming
}

fn now_unix_ms() -> Result<u128> {
    Ok(SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| StoreError::InvalidSystemTime)?
        .as_millis())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stale_handles_merge_writes_and_cannot_reuse_counters() {
        let dir = std::env::temp_dir().join(format!("envelope-merge-{}", now_nanos().unwrap()));
        let mut first = LocalStore::init(&dir, "Alice").unwrap();
        let second = LocalStore::open(&dir).unwrap();
        first
            .add_contact(Identity::generate("Bob").contact())
            .unwrap();
        assert!(second.save().is_err());
        let workers = [first, second].map(|mut store| {
            std::thread::spawn(move || {
                store
                    .create_outbound_text("Bob", "hi")
                    .unwrap()
                    .envelope
                    .message_counter
            })
        });
        let mut counters = workers.map(|worker| worker.join().unwrap());
        counters.sort();
        assert_eq!(counters, [1, 2]);
        let mut current = LocalStore::open(&dir).unwrap();
        assert_eq!(current.messages().len(), 2);
        current.state.next_message_counter = 0;
        current.write_state().unwrap();
        assert_eq!(
            current
                .create_outbound_text("Bob", "three")
                .unwrap()
                .envelope
                .message_counter,
            3
        );
        current.state.next_message_counter = u64::MAX;
        current.write_state().unwrap();
        assert!(current.create_outbound_text("Bob", "four").is_err());
        assert_eq!(current.messages().len(), 3);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn failed_commit_does_not_acknowledge_an_unsaved_import() {
        let dir = std::env::temp_dir().join(format!("envelope-retry-{}", now_nanos().unwrap()));
        let mut store = LocalStore::init(&dir, "Bob").unwrap();
        let alice = Identity::generate("Alice");
        store.add_contact(alice.contact()).unwrap();
        let envelope =
            envelope_core::encrypt_opaque_text(&alice, &store.contact(), "retry", 1).unwrap();
        let before = fs::read(store_path(&dir)).unwrap();
        let failure = store.update(|pending| {
            let outcome = pending.import_inner(&envelope.envelope_bytes)?;
            pending.dir = store_path(&dir); // A regular file cannot contain the temporary write.
            Ok(outcome)
        });
        assert!(failure.is_err());
        assert!(store.messages().is_empty());
        assert_eq!(fs::read(store_path(&dir)).unwrap(), before);
        assert!(matches!(
            store
                .import_opaque_envelope(&envelope.envelope_bytes)
                .unwrap(),
            ImportOutcome::Imported(_)
        ));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn ambiguous_names_do_not_override_explicit_key_ids() {
        let dir = std::env::temp_dir().join(format!("envelope-names-{}", now_nanos().unwrap()));
        let mut store = LocalStore::init(&dir, "Alice").unwrap();
        let bob = Identity::generate("Zed").contact();
        store
            .add_contact(Identity::generate(&bob.key_id).contact())
            .unwrap();
        store.add_contact(bob.clone()).unwrap();
        store
            .add_contact(Identity::generate("zed").contact())
            .unwrap();
        assert_eq!(store.find_contact(&bob.key_id), Some(&bob));
        assert!(store.create_outbound_text("ZED", "ambiguous").is_err());
        let mut invalid = bob.clone();
        invalid.key_id = store.contact().key_id;
        assert!(store.add_contact(invalid).is_err());
        assert_eq!(store.contacts().len(), 3);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn duplicate_import_is_detected() {
        let alice = Identity::generate("Alice");
        let bob = Identity::generate("Bob");
        let envelope =
            envelope_core::encrypt_opaque_text(&alice, &bob.contact(), "hello", 1).unwrap();
        let dir = std::env::temp_dir().join(format!(
            "envelope-store-test-{}",
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let mut store = LocalStore::init_with_identity(&dir, bob).unwrap();
        store.add_contact(alice.contact()).unwrap();

        assert!(matches!(
            store
                .import_opaque_envelope(&envelope.envelope_bytes)
                .unwrap(),
            ImportOutcome::Imported(_)
        ));
        assert!(matches!(
            store
                .import_opaque_envelope(&envelope.envelope_bytes)
                .unwrap(),
            ImportOutcome::Duplicate { .. }
        ));
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn concurrent_imports_commit_once_and_reject_broken_replay_state() {
        let dir = std::env::temp_dir().join(format!("envelope-inbox-{}", now_nanos().unwrap()));
        let mut bob = LocalStore::init(&dir, "Bob").unwrap();
        let alice = Identity::generate("Alice");
        bob.add_contact(alice.contact()).unwrap();
        let bytes = envelope_core::encrypt_opaque_text(&alice, &bob.contact(), "hello", 1)
            .unwrap()
            .envelope_bytes;
        let handles = [
            LocalStore::open(&dir).unwrap(),
            LocalStore::open(&dir).unwrap(),
        ];
        let outcomes = std::thread::scope(|scope| {
            let workers = handles.map(|mut store| {
                let bytes = &bytes;
                scope.spawn(move || store.import_opaque_envelope(bytes).unwrap())
            });
            workers.map(|worker| worker.join().unwrap())
        });
        assert!(matches!(
            outcomes,
            [ImportOutcome::Imported(_), ImportOutcome::Duplicate { .. }]
                | [ImportOutcome::Duplicate { .. }, ImportOutcome::Imported(_)]
        ));
        let mut current = LocalStore::open(&dir).unwrap();
        assert_eq!(current.messages().len(), 1);
        current.state.received_envelopes[0].envelope_sha256 = None;
        current.write_state().unwrap();
        assert!(matches!(
            bob.import_opaque_envelope(&bytes).unwrap(),
            ImportOutcome::Duplicate { .. }
        ));
        assert_eq!(
            LocalStore::open(&dir).unwrap().state.received_envelopes[0].envelope_sha256,
            Some(envelope_core::sha256_hex(&bytes))
        );
        let saved = bob.state.clone();
        for damage in 0..5 {
            current.state = saved.clone();
            match damage {
                0 => current.state.messages.clear(),
                1 => current.state.received_envelopes.clear(),
                2 => current.state.messages[0].text = "different".into(),
                3 => current.state.messages[0].message_counter += 1,
                _ => current
                    .state
                    .received_envelopes
                    .push(saved.received_envelopes[0].clone()),
            }
            current.write_state().unwrap();
            assert!(bob.import_opaque_envelope(&bytes).is_err());
            assert_eq!(bob.messages()[0].text, "hello");
        }
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn reused_message_counter_is_detected() {
        let alice = Identity::generate("Alice");
        let bob = Identity::generate("Bob");
        let first = envelope_core::encrypt_opaque_text(&alice, &bob.contact(), "one", 7).unwrap();
        let replay = envelope_core::encrypt_opaque_text(&alice, &bob.contact(), "two", 7).unwrap();
        let dir = std::env::temp_dir().join(format!(
            "envelope-store-replay-test-{}",
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let mut store = LocalStore::init_with_identity(&dir, bob).unwrap();
        store.add_contact(alice.contact()).unwrap();

        assert!(matches!(
            store.import_opaque_envelope(&first.envelope_bytes).unwrap(),
            ImportOutcome::Imported(_)
        ));
        assert!(matches!(
            store.import_opaque_envelope(&replay.envelope_bytes).unwrap(),
            ImportOutcome::Replay {
                sender_key_id,
                message_counter: 7,
            } if sender_key_id == alice.public.key_id
        ));
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn outbound_message_increments_counter() {
        let alice = Identity::generate("Alice");
        let bob = Identity::generate("Bob");
        let dir = std::env::temp_dir().join(format!(
            "envelope-store-send-test-{}",
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let mut store = LocalStore::init_with_identity(&dir, alice).unwrap();
        store.add_contact(bob.contact()).unwrap();

        let first = store.create_outbound_text("Bob", "one").unwrap();
        let second = store.create_outbound_text("Bob", "two").unwrap();

        assert_eq!(first.envelope.message_counter, 1);
        assert_eq!(second.envelope.message_counter, 2);
        assert_eq!(store.messages().len(), 2);
        let _ = fs::remove_dir_all(dir);
    }
}
