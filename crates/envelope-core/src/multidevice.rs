//! Root-authorized independent device keys. Account identity stays inside the
//! authenticated event; the existing opaque transport uses only device keys.
use crate::{
    Contact, Identity, decode_bytes, decrypt_opaque_payload, encode_bytes, encrypt_opaque_payload,
    sign_context_payload, verify_contact_signature,
};
use anyhow::{Context, Result, ensure};
use rand_core::{OsRng, RngCore};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::HashSet;

pub const MULTIDEVICE_VERSION: u16 = 1;
pub const MAX_ACTIVE_DEVICES: usize = 8;
pub const MAX_REVOKED_DEVICES: usize = 256;
pub const MAX_EVENT_BYTES: usize = 4 * 1024 * 1024;
pub const MAX_SAFE_JSON_INTEGER: u64 = (1_u64 << 53) - 1;
pub const MAX_AUTHORIZATION_LIFETIME_MS: u64 = 366 * 24 * 60 * 60 * 1000;
const CLOCK_SKEW_MS: u64 = 300_000;
const PAIRING_CONTEXT: &str = "envelope/multidevice/v1/pairing-request";
const CERTIFICATE_CONTEXT: &str = "envelope/multidevice/v1/device-certificate";
const ROSTER_CONTEXT: &str = "envelope/multidevice/v1/device-roster";
const EVENT_MIME: &str = "application/vnd.envelope.multidevice-event+json; version=1";

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct PairingRequest {
    pub version: u16,
    pub device_id: String,
    pub device_contact: Contact,
    pub generation: u64,
    pub challenge: String,
    pub created_at_unix_ms: u64,
    pub expires_at_unix_ms: u64,
    pub signature: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct PairingProof {
    pub created_at_unix_ms: u64,
    pub expires_at_unix_ms: u64,
    pub signature: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct DeviceCertificate {
    pub version: u16,
    pub root_contact: Contact,
    pub device_id: String,
    pub device_contact: Contact,
    pub generation: u64,
    pub pairing_challenge: String,
    // Preserve the signed representation of previously registered certificates.
    // New registrations require this proof at the directory admission boundary.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub pairing_proof: Option<PairingProof>,
    pub granted_at_unix_ms: u64,
    pub expires_at_unix_ms: u64,
    pub signature: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct DeviceRoster {
    pub version: u16,
    pub root_contact: Contact,
    pub roster_version: u64,
    pub issued_at_unix_ms: u64,
    pub expires_at_unix_ms: u64,
    pub devices: Vec<DeviceCertificate>,
    pub revoked_device_ids: Vec<String>,
    pub signature: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct MultiDeviceEvent {
    pub version: u16,
    pub logical_message_id: String,
    pub conversation_id: String,
    pub sender_account_id: String,
    pub recipient_account_id: String,
    pub sender_device_id: String,
    pub sender_device_generation: u64,
    pub event_kind: String,
    pub created_at_unix_ms: u64,
    pub payload: Value,
}

fn token(name: &str, value: &str) -> Result<()> {
    ensure!(
        !value.trim().is_empty() && value.len() <= 256 && !value.chars().any(char::is_control),
        "invalid {name}"
    );
    Ok(())
}

fn lifetime(issued: u64, expires: u64, now: u64) -> Result<()> {
    ensure!(
        now > 0
            && now <= MAX_SAFE_JSON_INTEGER
            && issued > 0
            && issued <= MAX_SAFE_JSON_INTEGER
            && expires <= MAX_SAFE_JSON_INTEGER
            && issued <= now.saturating_add(CLOCK_SKEW_MS)
            && expires > issued
            && expires > now,
        "expired or invalid lifetime"
    );
    ensure!(
        expires - issued <= MAX_AUTHORIZATION_LIFETIME_MS,
        "authorization lifetime exceeds 366 days"
    );
    Ok(())
}

fn challenge(value: &str) -> Result<()> {
    let bytes = decode_bytes(value, "pairing challenge")?;
    ensure!(
        bytes.len() == 32 && encode_bytes(&bytes) == value,
        "invalid pairing challenge"
    );
    Ok(())
}

/// Display names may change; account identity is determined by both public keys.
pub fn same_contact_keys(a: &Contact, b: &Contact) -> bool {
    a.version == b.version
        && a.key_id == b.key_id
        && a.signing_public == b.signing_public
        && a.agreement_public == b.agreement_public
}

fn unsigned<T: Serialize>(value: &T) -> Result<Vec<u8>> {
    let mut value = serde_json::to_value(value)?;
    value
        .as_object_mut()
        .context("signed object must be an object")?
        .remove("signature");
    // serde_json maps are sorted by default. All callers sign/verify through
    // this Rust API, so field order from other clients is immaterial.
    Ok(serde_json::to_vec(&value)?)
}

pub fn generate_device(
    display_name: String,
    device_id: String,
    generation: u64,
    now: u64,
    pairing_ttl_seconds: u64,
) -> Result<(Identity, PairingRequest)> {
    token("display_name", &display_name)?;
    token("device_id", &device_id)?;
    ensure!(
        generation > 0
            && generation <= MAX_SAFE_JSON_INTEGER
            && now > 0
            && now <= MAX_SAFE_JSON_INTEGER
            && (1..=3600).contains(&pairing_ttl_seconds),
        "invalid device generation or pairing lifetime"
    );
    let identity = Identity::generate(display_name);
    let mut random = [0u8; 32];
    OsRng.fill_bytes(&mut random);
    let mut request = PairingRequest {
        version: MULTIDEVICE_VERSION,
        device_id,
        device_contact: identity.contact(),
        generation,
        challenge: encode_bytes(&random),
        created_at_unix_ms: now,
        expires_at_unix_ms: now
            .checked_add(pairing_ttl_seconds * 1000)
            .context("pairing lifetime overflow")?,
        signature: String::new(),
    };
    request.signature = sign_context_payload(&identity, PAIRING_CONTEXT, &unsigned(&request)?)?;
    verify_pairing_request(&request, now)?;
    Ok((identity, request))
}

pub fn verify_pairing_request(request: &PairingRequest, now: u64) -> Result<()> {
    ensure!(
        request.version == MULTIDEVICE_VERSION
            && request.generation > 0
            && request.generation <= MAX_SAFE_JSON_INTEGER,
        "unsupported pairing version or generation"
    );
    token("device_id", &request.device_id)?;
    request.device_contact.validate()?;
    challenge(&request.challenge)?;
    lifetime(request.created_at_unix_ms, request.expires_at_unix_ms, now)?;
    ensure!(
        request.expires_at_unix_ms - request.created_at_unix_ms <= 3_600_000,
        "pairing lifetime too long"
    );
    verify_contact_signature(
        &request.device_contact,
        PAIRING_CONTEXT,
        &unsigned(request)?,
        &request.signature,
    )
    .context("invalid device pairing proof")
}

pub fn authorize_device(
    root: &Identity,
    request: &PairingRequest,
    confirmed_challenge: &str,
    now: u64,
    certificate_expires: u64,
) -> Result<DeviceCertificate> {
    root.validate()?;
    verify_pairing_request(request, now)?;
    ensure!(
        confirmed_challenge == request.challenge,
        "pairing confirmation challenge mismatch"
    );
    let mut certificate = DeviceCertificate {
        version: MULTIDEVICE_VERSION,
        root_contact: root.contact(),
        device_id: request.device_id.clone(),
        device_contact: request.device_contact.clone(),
        generation: request.generation,
        pairing_challenge: request.challenge.clone(),
        pairing_proof: Some(PairingProof {
            created_at_unix_ms: request.created_at_unix_ms,
            expires_at_unix_ms: request.expires_at_unix_ms,
            signature: request.signature.clone(),
        }),
        granted_at_unix_ms: now,
        expires_at_unix_ms: certificate_expires,
        signature: String::new(),
    };
    certificate.signature =
        sign_context_payload(root, CERTIFICATE_CONTEXT, &unsigned(&certificate)?)?;
    verify_certificate(&certificate, &root.public, now)?;
    Ok(certificate)
}

pub fn verify_certificate(
    certificate: &DeviceCertificate,
    expected_root: &Contact,
    now: u64,
) -> Result<()> {
    ensure!(
        certificate.version == MULTIDEVICE_VERSION
            && certificate.generation > 0
            && certificate.generation <= MAX_SAFE_JSON_INTEGER,
        "unsupported certificate version or generation"
    );
    token("device_id", &certificate.device_id)?;
    expected_root.validate()?;
    certificate.root_contact.validate()?;
    certificate.device_contact.validate()?;
    ensure!(
        same_contact_keys(expected_root, &certificate.root_contact),
        "device certificate belongs to another account"
    );
    ensure!(
        certificate.device_contact.signing_public != expected_root.signing_public
            && certificate.device_contact.agreement_public != expected_root.agreement_public,
        "device keys must be independent from root keys"
    );
    challenge(&certificate.pairing_challenge)?;
    lifetime(
        certificate.granted_at_unix_ms,
        certificate.expires_at_unix_ms,
        now,
    )?;
    verify_contact_signature(
        expected_root,
        CERTIFICATE_CONTEXT,
        &unsigned(certificate)?,
        &certificate.signature,
    )
    .context("invalid root device certificate signature")?;
    if let Some(proof) = &certificate.pairing_proof {
        // Check the short-lived request at authorization time. Daily messages
        // and recovery still use the certificate's own validity period.
        let request = PairingRequest {
            version: certificate.version,
            device_id: certificate.device_id.clone(),
            device_contact: certificate.device_contact.clone(),
            generation: certificate.generation,
            challenge: certificate.pairing_challenge.clone(),
            created_at_unix_ms: proof.created_at_unix_ms,
            expires_at_unix_ms: proof.expires_at_unix_ms,
            signature: proof.signature.clone(),
        };
        verify_pairing_request(&request, certificate.granted_at_unix_ms)?;
    }
    Ok(())
}

pub fn create_roster(
    root: &Identity,
    roster_version: u64,
    devices: Vec<DeviceCertificate>,
    revoked_device_ids: Vec<String>,
    now: u64,
    roster_expires: u64,
) -> Result<DeviceRoster> {
    root.validate()?;
    let mut roster = DeviceRoster {
        version: MULTIDEVICE_VERSION,
        root_contact: root.contact(),
        roster_version,
        issued_at_unix_ms: now,
        expires_at_unix_ms: roster_expires,
        devices,
        revoked_device_ids,
        signature: String::new(),
    };
    roster.signature = sign_context_payload(root, ROSTER_CONTEXT, &unsigned(&roster)?)?;
    verify_roster(&roster, &root.public, roster_version, now)?;
    Ok(roster)
}

pub fn verify_roster(
    roster: &DeviceRoster,
    expected_root: &Contact,
    min_version: u64,
    now: u64,
) -> Result<()> {
    ensure!(
        roster.version == MULTIDEVICE_VERSION
            && roster.roster_version > 0
            && roster.roster_version <= MAX_SAFE_JSON_INTEGER
            && min_version <= MAX_SAFE_JSON_INTEGER,
        "unsupported roster version"
    );
    ensure!(
        roster.roster_version >= min_version,
        "device roster version rollback"
    );
    expected_root.validate()?;
    roster.root_contact.validate()?;
    ensure!(
        same_contact_keys(expected_root, &roster.root_contact),
        "device roster belongs to another account"
    );
    lifetime(roster.issued_at_unix_ms, roster.expires_at_unix_ms, now)?;
    ensure!(
        roster.devices.len() <= MAX_ACTIVE_DEVICES
            && roster.revoked_device_ids.len() <= MAX_REVOKED_DEVICES,
        "device roster size limit exceeded"
    );
    verify_contact_signature(
        expected_root,
        ROSTER_CONTEXT,
        &unsigned(roster)?,
        &roster.signature,
    )
    .context("invalid root device roster signature")?;
    let mut revoked = HashSet::new();
    for id in &roster.revoked_device_ids {
        token("revoked device_id", id)?;
        ensure!(revoked.insert(id), "duplicate revoked device ID");
    }
    let mut ids = HashSet::new();
    let mut key_ids = HashSet::new();
    let mut signing_keys = HashSet::new();
    let mut agreement_keys = HashSet::new();
    for certificate in &roster.devices {
        verify_certificate(certificate, expected_root, now)?;
        ensure!(
            ids.insert(&certificate.device_id)
                && key_ids.insert(&certificate.device_contact.key_id)
                && signing_keys.insert(&certificate.device_contact.signing_public)
                && agreement_keys.insert(&certificate.device_contact.agreement_public),
            "duplicate device ID or device keys"
        );
        ensure!(
            !revoked.contains(&certificate.device_id),
            "revoked device appears in active roster"
        );
    }
    Ok(())
}

/// A valid certificate alone does not grant current messaging authority.
pub fn verify_active_certificate(
    certificate: &DeviceCertificate,
    roster: &DeviceRoster,
    now: u64,
) -> Result<()> {
    verify_roster(roster, &certificate.root_contact, 0, now)?;
    require_membership(certificate, roster)
}

fn require_membership(certificate: &DeviceCertificate, roster: &DeviceRoster) -> Result<()> {
    // verify_roster validated every certificate, including the exact match below.
    ensure!(
        !roster.revoked_device_ids.contains(&certificate.device_id),
        "device has been revoked"
    );
    ensure!(
        roster.devices.iter().any(|active| active == certificate),
        "device certificate is not active in roster"
    );
    Ok(())
}

fn verify_participants(
    sender: &DeviceCertificate,
    sender_roster: &DeviceRoster,
    recipient: &DeviceCertificate,
    recipient_roster: &DeviceRoster,
    now: u64,
) -> Result<()> {
    verify_active_certificate(sender, sender_roster, now)?;
    if sender.root_contact.key_id == recipient.root_contact.key_id {
        // A mirror cannot combine sender membership before revocation with
        // recipient membership in a later snapshot of the same account.
        ensure!(
            sender_roster == recipient_roster,
            "inconsistent account rosters"
        );
        require_membership(recipient, sender_roster)
    } else {
        verify_active_certificate(recipient, recipient_roster, now)
    }
}

fn device_owns(identity: &Identity, certificate: &DeviceCertificate) -> Result<()> {
    identity.validate()?;
    ensure!(
        same_contact_keys(&identity.public, &certificate.device_contact),
        "device private identity does not match certificate"
    );
    Ok(())
}

fn validate_event(
    event: &MultiDeviceEvent,
    sender: &DeviceCertificate,
    recipient: &DeviceCertificate,
    now: u64,
) -> Result<()> {
    ensure!(
        event.version == MULTIDEVICE_VERSION,
        "unsupported multi-device event version"
    );
    for (name, value) in [
        ("logical_message_id", event.logical_message_id.as_str()),
        ("conversation_id", &event.conversation_id),
        ("event_kind", &event.event_kind),
        ("recipient_account_id", &event.recipient_account_id),
    ] {
        token(name, value)?;
    }
    ensure!(
        event.recipient_account_id.len() == 32
            && event
                .recipient_account_id
                .bytes()
                .all(|b| b.is_ascii_hexdigit()),
        "invalid recipient account key ID"
    );
    ensure!(
        event.sender_account_id == sender.root_contact.key_id
            && event.sender_device_id == sender.device_id
            && event.sender_device_generation == sender.generation,
        "event sender account or device binding mismatch"
    );
    ensure!(
        recipient.root_contact.key_id == event.recipient_account_id
            || recipient.root_contact.key_id == event.sender_account_id,
        "event is not addressed to this account or its self mirror"
    );
    ensure!(
        event.created_at_unix_ms > 0
            && event.created_at_unix_ms <= MAX_SAFE_JSON_INTEGER
            && event.created_at_unix_ms <= now.saturating_add(CLOCK_SKEW_MS),
        "invalid event timestamp"
    );
    Ok(())
}

/// A participant's certificate paired with the roster to check it against.
/// Both are untrusted until verified by `seal` or `open`.
#[derive(Clone, Copy)]
pub struct RosterEntry<'a>(pub &'a DeviceCertificate, pub &'a DeviceRoster);

pub fn seal(
    identity: &Identity,
    RosterEntry(sender, sender_roster): RosterEntry<'_>,
    RosterEntry(recipient, recipient_roster): RosterEntry<'_>,
    event: &MultiDeviceEvent,
    message_counter: u64,
    now: u64,
) -> Result<Value> {
    verify_participants(sender, sender_roster, recipient, recipient_roster, now)?;
    device_owns(identity, sender)?;
    validate_event(event, sender, recipient, now)?;
    ensure!(
        message_counter > 0 && message_counter <= MAX_SAFE_JSON_INTEGER,
        "message counter must be a positive safe JSON integer"
    );
    let payload = serde_json::to_vec(event)?;
    ensure!(
        payload.len() <= MAX_EVENT_BYTES,
        "multi-device event size limit exceeded"
    );
    let envelope = encrypt_opaque_payload(
        identity,
        &recipient.device_contact,
        "multidevice_event",
        EVENT_MIME,
        None,
        &payload,
        message_counter,
    )?;
    Ok(
        json!({ "envelope_b64":encode_bytes(&envelope.envelope_bytes), "envelope_id":envelope.envelope_id,
        "sender_key_id":envelope.sender_key_id, "recipient_key_id":envelope.recipient_key_id,
        "transport_conversation_id":envelope.conversation_id,"created_at_unix_ms":envelope.created_at_unix_ms,
        "message_counter":envelope.message_counter,"event":event }),
    )
}

pub fn open(
    identity: &Identity,
    RosterEntry(recipient, recipient_roster): RosterEntry<'_>,
    RosterEntry(sender, sender_roster): RosterEntry<'_>,
    envelope_b64: &str,
    now: u64,
) -> Result<Value> {
    verify_participants(sender, sender_roster, recipient, recipient_roster, now)?;
    device_owns(identity, recipient)?;
    // A full event plus its header rounds up to the next MiB *before*
    // appending the ephemeral key and authentication tag.
    const MAX_CIPHERTEXT: usize =
        MAX_EVENT_BYTES + 1024 * 1024 + crate::OPAQUE_OFFLINE_ENVELOPE_EPHEMERAL_PUBLIC_BYTES + 16;
    ensure!(
        envelope_b64.len() <= (MAX_CIPHERTEXT * 4).div_ceil(3),
        "multi-device ciphertext size limit exceeded"
    );
    let bytes = decode_bytes(envelope_b64, "envelope_b64")?;
    ensure!(
        encode_bytes(&bytes) == envelope_b64,
        "noncanonical multi-device ciphertext"
    );
    let decrypted = decrypt_opaque_payload(identity, &sender.device_contact, &bytes)?;
    ensure!(
        decrypted.payload_kind == "multidevice_event"
            && decrypted.mime == EVENT_MIME
            && decrypted.filename.is_none()
            && decrypted.message_counter > 0
            && decrypted.message_counter <= MAX_SAFE_JSON_INTEGER,
        "not a multi-device event envelope"
    );
    ensure!(
        decrypted.payload_bytes.len() <= MAX_EVENT_BYTES,
        "multi-device event size limit exceeded"
    );
    let event: MultiDeviceEvent =
        serde_json::from_slice(&decrypted.payload_bytes).context("parse multi-device event")?;
    validate_event(&event, sender, recipient, now)?;
    Ok(
        json!({ "event":event,"envelope_id":decrypted.envelope_id,"sender_key_id":decrypted.sender_key_id,
        "recipient_key_id":decrypted.recipient_key_id,"transport_conversation_id":decrypted.conversation_id,
        "message_counter":decrypted.message_counter }),
    )
}

mod groups;

/// JSON commands intentionally never return root private material. The only
/// private object returned is the freshly generated independent device identity.
#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Command {
    GroupStep {
        me: String,
        actor: String,
        log: Vec<Value>,
        action: Option<Value>,
        now_unix_ms: u64,
    },
    GenerateDevice {
        display_name: String,
        device_id: String,
        generation: u64,
        now_unix_ms: u64,
        pairing_ttl_seconds: u64,
    },
    AuthorizeDevice {
        root_identity_json: String,
        pairing_request: PairingRequest,
        confirmed_challenge: String,
        now_unix_ms: u64,
        certificate_expires_at_unix_ms: u64,
    },
    CreateRoster {
        root_identity_json: String,
        roster_version: u64,
        devices: Vec<DeviceCertificate>,
        revoked_device_ids: Vec<String>,
        now_unix_ms: u64,
        roster_expires_at_unix_ms: u64,
    },
    VerifyCertificate {
        certificate: DeviceCertificate,
        expected_root_contact: Contact,
        now_unix_ms: u64,
    },
    VerifyRoster {
        roster: DeviceRoster,
        expected_root_contact: Contact,
        min_roster_version: u64,
        now_unix_ms: u64,
    },
    Seal {
        device_identity_json: String,
        sender_certificate: DeviceCertificate,
        sender_roster: DeviceRoster,
        recipient_certificate: DeviceCertificate,
        recipient_roster: DeviceRoster,
        event: MultiDeviceEvent,
        message_counter: u64,
        now_unix_ms: u64,
    },
    Open {
        device_identity_json: String,
        recipient_certificate: DeviceCertificate,
        recipient_roster: DeviceRoster,
        sender_certificate: DeviceCertificate,
        sender_roster: DeviceRoster,
        envelope_b64: String,
        now_unix_ms: u64,
    },
}

fn identity(json: &str) -> Result<Identity> {
    let identity: Identity = serde_json::from_str(json).context("parse device/root identity")?;
    identity.validate()?;
    Ok(identity)
}

pub fn command(input: &str) -> Result<Value> {
    ensure!(
        input.len() <= 32 * 1024 * 1024,
        "multi-device command size limit exceeded"
    );
    match serde_json::from_str::<Command>(input).context("parse multi-device command")? {
        Command::GroupStep {me,actor,log,action,now_unix_ms} => {
            if let Some(ref a)=action {
                ensure!(a["time"].as_u64().is_some_and(|t| t <= now_unix_ms.saturating_add(CLOCK_SKEW_MS)), "future group action");
            }
            groups::step(&me,&actor,log,action)
        }
        Command::GenerateDevice {
            display_name,
            device_id,
            generation,
            now_unix_ms,
            pairing_ttl_seconds,
        } => {
            let (identity, request) = generate_device(
                display_name,
                device_id,
                generation,
                now_unix_ms,
                pairing_ttl_seconds,
            )?;
            Ok(
                json!({"identity_json":serde_json::to_string(&identity)?,"device_contact":identity.public,"pairing_request":request}),
            )
        }
        Command::AuthorizeDevice {
            root_identity_json,
            pairing_request,
            confirmed_challenge,
            now_unix_ms,
            certificate_expires_at_unix_ms,
        } => Ok(
            json!({"certificate":authorize_device(&identity(&root_identity_json)?, &pairing_request,
                &confirmed_challenge, now_unix_ms, certificate_expires_at_unix_ms)?}),
        ),
        Command::CreateRoster {
            root_identity_json,
            roster_version,
            devices,
            revoked_device_ids,
            now_unix_ms,
            roster_expires_at_unix_ms,
        } => Ok(
            json!({"roster":create_roster(&identity(&root_identity_json)?, roster_version, devices,
                revoked_device_ids, now_unix_ms, roster_expires_at_unix_ms)?}),
        ),
        Command::VerifyCertificate {
            certificate,
            expected_root_contact,
            now_unix_ms,
        } => {
            verify_certificate(&certificate, &expected_root_contact, now_unix_ms)?;
            Ok(json!({"certificate":certificate,"valid":true}))
        }
        Command::VerifyRoster {
            roster,
            expected_root_contact,
            min_roster_version,
            now_unix_ms,
        } => {
            verify_roster(
                &roster,
                &expected_root_contact,
                min_roster_version,
                now_unix_ms,
            )?;
            Ok(json!({"roster":roster,"valid":true}))
        }
        Command::Seal {
            device_identity_json,
            sender_certificate,
            sender_roster,
            recipient_certificate,
            recipient_roster,
            event,
            message_counter,
            now_unix_ms,
        } => seal(
            &identity(&device_identity_json)?,
            RosterEntry(&sender_certificate, &sender_roster),
            RosterEntry(&recipient_certificate, &recipient_roster),
            &event,
            message_counter,
            now_unix_ms,
        ),
        Command::Open {
            device_identity_json,
            recipient_certificate,
            recipient_roster,
            sender_certificate,
            sender_roster,
            envelope_b64,
            now_unix_ms,
        } => open(
            &identity(&device_identity_json)?,
            RosterEntry(&recipient_certificate, &recipient_roster),
            RosterEntry(&sender_certificate, &sender_roster),
            &envelope_b64,
            now_unix_ms,
        ),
    }
}

#[cfg(test)]
mod tests;
