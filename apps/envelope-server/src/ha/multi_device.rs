//! Root-authorized device directory, replicated with the same HA transaction as
//! its public-key indexes. Each device uses its own HA actor and mailbox.
use super::business::contact_key;
use crate::storage::v2::{ObjectChange, V2Store, digest};
use anyhow::{Context, Result, ensure};
use envelope_core::{
    Contact,
    multidevice::{DeviceCertificate, DeviceRoster, verify_roster},
};
use envelope_server_core::ha::{
    PublishDeviceRosterBody, RegisterRouteBody, RequestAuth, RequestKind, StoreEnvelopeBody,
};
use serde::{Deserialize, Serialize};

#[cfg(test)]
#[path = "multi_device_tests.rs"]
mod tests;

pub fn roster_key(owner: &str) -> String {
    format!("device-roster/{}", digest(owner.as_bytes()))
}
pub fn member_key(device_key_id: &str) -> String {
    format!("device-member/{}", digest(device_key_id.as_bytes()))
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DeviceMembership {
    pub owner_key_id: String,
    pub certificate: DeviceCertificate,
    pub active: bool,
}

pub async fn registered_device_contact(store: &V2Store, actor: &str) -> Result<Option<Contact>> {
    let Some(object) = store.object(&member_key(actor)).await? else {
        return Ok(None);
    };
    let member: DeviceMembership = serde_json::from_slice(&object.value)?;
    Ok(Some(member.certificate.device_contact))
}

/// Returns None for a root/other transport principal. Known device principals
/// always remain indexed after removal so a revoked key cannot re-register.
pub async fn device_contact(store: &V2Store, actor: &str, now: u64) -> Result<Option<Contact>> {
    Ok(active_device(store, actor, now).await?.map(|d| d.cert.device_contact))
}

pub(super) struct ActiveDevice {
    cert: DeviceCertificate,
    version: u64,
}

impl ActiveDevice {
    pub(super) fn matches(&self, contact: &Contact, endpoint: &envelope_core::DeviceEndpointUpdate) -> bool {
        contact == &self.cert.device_contact
            && endpoint.owner_identity_key_id == contact.key_id
            && endpoint.device_id == self.cert.device_id
            && endpoint.device_list_version == self.version
    }
}

pub(super) async fn active_device(store: &V2Store, actor: &str, now: u64) -> Result<Option<ActiveDevice>> {
    let Some(object) = store.object(&member_key(actor)).await? else {
        return Ok(None);
    };
    let member: DeviceMembership = serde_json::from_slice(&object.value)?;
    ensure!(member.active, "AUTH_FAILED: device revoked");
    let roster_object = store
        .object(&roster_key(&member.owner_key_id))
        .await?
        .context("AUTH_FAILED: device directory missing")?;
    let roster: DeviceRoster = serde_json::from_slice(&roster_object.value)?;
    verify_roster(&roster, &roster.root_contact, roster.roster_version, now)
        .context("AUTH_FAILED: device directory invalid or expired")?;
    ensure!(
        roster
            .devices
            .iter()
            .any(|certificate| certificate == &member.certificate),
        "AUTH_FAILED: device is not in current directory"
    );
    ensure!(
        member.certificate.device_contact.key_id == actor,
        "AUTH_FAILED: device identity mismatch"
    );
    ensure!(
        member.owner_key_id == roster.root_contact.key_id
            && member.certificate.root_contact == roster.root_contact,
        "AUTH_FAILED: device owner mismatch"
    );
    Ok(Some(ActiveDevice { cert: member.certificate, version: roster.roster_version }))
}

// Preserve single-device endpoints. A registered device cannot advertise
// its sibling's ID or reuse a signed announcement from an earlier roster.
pub(super) async fn route_actor(
    store: &V2Store,
    actor: &str,
    route: RegisterRouteBody,
    now: u64,
) -> Result<Contact> {
    let contact = route.owner_contact;
    contact.validate()?;
    ensure!(actor == contact.key_id && route.endpoint.owner_identity_key_id == actor,
            "AUTH_FAILED: route owner mismatch");
    if let Some(device) = active_device(store, actor, now).await? {
        ensure!(device.matches(&contact, &route.endpoint),
                "AUTH_FAILED: route device or roster mismatch");
    }
    Ok(contact)
}

/// Repeat at the final authority transaction after applying its observed head.
/// The caller must CAS that same head so a concurrent revocation fences it.
pub async fn check_request_devices(
    store: &V2Store,
    auth: &RequestAuth,
    body: &[u8],
    now: u64,
) -> Result<()> {
    if auth.request_kind == RequestKind::RegisterRoute {
        route_actor(store, &auth.actor_id, serde_json::from_slice(body)?, now).await?;
        return Ok(());
    }
    device_contact(store, &auth.actor_id, now).await?;
    if auth.request_kind == RequestKind::StoreEnvelope {
        let submitted: StoreEnvelopeBody = serde_json::from_slice(body)?;
        device_contact(store, &submitted.binding.recipient_key_id, now).await?;
    } else if auth.request_kind == RequestKind::PublishDeviceRoster {
        let submitted: PublishDeviceRosterBody = serde_json::from_slice(body)?;
        check_key_roles(store, &submitted.roster).await?;
    }
    Ok(())
}

// The root directory and device membership use different keys. A CAS on
// just the keys being written cannot prevent concurrent opposite-role claims.
// Run on both replicas during preparation and again at the fenced head.
async fn check_key_roles(store: &V2Store, roster: &DeviceRoster) -> Result<()> {
    ensure!(
        store.object(&member_key(&roster.root_contact.key_id)).await?.is_none(),
        "ID_CONFLICT: device identity cannot register an account"
    );
    for certificate in &roster.devices {
        ensure!(
            store.object(&roster_key(&certificate.device_contact.key_id)).await?.is_none(),
            "ID_CONFLICT: account identity cannot register as a device"
        );
    }
    Ok(())
}

async fn change<T: Serialize>(
    store: &V2Store,
    key: String,
    kind: &str,
    value: &T,
) -> Result<ObjectChange> {
    let expected_version = store.object(&key).await?.map(|o| o.version).unwrap_or(0);
    Ok(ObjectChange {
        key,
        kind: kind.into(),
        expected_version,
        terminal: false,
        value: serde_json::to_vec(value)?,
    })
}

pub async fn prepare_roster(
    store: &V2Store,
    request: &PublishDeviceRosterBody,
    actor: &Contact,
    now: u64,
) -> Result<Vec<ObjectChange>> {
    let roster = &request.roster;
    ensure!(
        roster.root_contact == *actor,
        "AUTH_FAILED: roster owner mismatch"
    );
    verify_roster(roster, actor, 1, now).context("AUTH_FAILED: invalid device roster")?;
    ensure!(roster.devices.len() <= 8, "RATE_LIMITED: device count");
    check_key_roles(store, roster).await?;
    let key = roster_key(&actor.key_id);
    let previous = store.object(&key).await?;
    ensure!(
        previous.as_ref().map(|o| o.version).unwrap_or(0) == request.expected_version.0,
        "OBJECT_VERSION_CONFLICT"
    );
    let prior: Option<DeviceRoster> = previous
        .map(|o| serde_json::from_slice(&o.value))
        .transpose()?;
    if let Some(prior) = &prior {
        ensure!(
            roster.roster_version
                == prior
                    .roster_version
                    .checked_add(1)
                    .context("ID_CONFLICT: roster version overflow")?,
            "ID_CONFLICT: device roster version must advance by one"
        );
        ensure!(
            prior
                .revoked_device_ids
                .iter()
                .all(|id| roster.revoked_device_ids.contains(id)),
            "ID_CONFLICT: device revocation rollback"
        );
        for old in &prior.devices {
            if let Some(new) = roster.devices.iter().find(|c| c.device_id == old.device_id) {
                ensure!(
                    new == old,
                    "ID_CONFLICT: active device certificate replacement requires a new device ID"
                );
            } else {
                ensure!(
                    roster.revoked_device_ids.contains(&old.device_id),
                    "ID_CONFLICT: removed device must be revoked"
                );
            }
        }
    } else {
        ensure!(
            roster.roster_version == 1,
            "ID_CONFLICT: initial device roster version must be one"
        );
    }
    // Bind the change to the same version used to check the transition.
    // A second read here could adopt a newer version without checking it.
    let mut changes = vec![ObjectChange {
        key,
        kind: "device_roster".into(),
        expected_version: request.expected_version.0,
        terminal: false,
        value: serde_json::to_vec(roster)?,
    }];
    if let Some(prior) = prior {
        for old in prior.devices.iter().filter(|old| {
            !roster
                .devices
                .iter()
                .any(|new| new.device_id == old.device_id)
        }) {
            changes.push(
                change(
                    store,
                    member_key(&old.device_contact.key_id),
                    "device_member",
                    &DeviceMembership {
                        owner_key_id: actor.key_id.clone(),
                        certificate: old.clone(),
                        active: false,
                    },
                )
                .await?,
            );
        }
    }
    for certificate in &roster.devices {
        let key = member_key(&certificate.device_contact.key_id);
        if let Some(existing) = store.object(&key).await? {
            let old: DeviceMembership = serde_json::from_slice(&existing.value)?;
            ensure!(
                old.owner_key_id == actor.key_id && old.active && old.certificate == *certificate,
                "ID_CONFLICT: device key is already bound or revoked"
            );
            continue;
        }
        ensure!(
            certificate.pairing_proof.is_some(),
            "AUTH_FAILED: new device requires a signed pairing proof"
        );
        changes.push(ObjectChange {
            key,
            kind: "device_member".into(),
            expected_version: 0,
            terminal: false,
            value: serde_json::to_vec(&DeviceMembership {
                owner_key_id: actor.key_id.clone(),
                certificate: certificate.clone(),
                active: true,
            })?,
        });
    }
    if let Some(existing) = store.object(&contact_key(&actor.key_id)).await? {
        let old: Contact = serde_json::from_slice(&existing.value)?;
        ensure!(
            old.signing_public == actor.signing_public
                && old.agreement_public == actor.agreement_public,
            "ID_CONFLICT: account public key changed"
        );
    } else {
        changes.push(change(store, contact_key(&actor.key_id), "contact", actor).await?);
    }
    Ok(changes)
}

pub async fn lookup_roster(
    store: &V2Store,
    owner: &str,
    device: &str,
) -> Result<serde_json::Value> {
    ensure!(
        owner.is_empty() != device.is_empty(),
        "AUTH_FAILED: specify exactly one account or device key"
    );
    ensure!(
        owner.len() <= 128 && device.len() <= 128,
        "AUTH_FAILED: directory key length"
    );
    let owner = if device.is_empty() {
        owner.to_owned()
    } else {
        let object = store
            .object(&member_key(device))
            .await?
            .context("AUTH_FAILED: unknown device")?;
        let member: DeviceMembership = serde_json::from_slice(&object.value)?;
        member.owner_key_id
    };
    let object = store
        .object(&roster_key(&owner))
        .await?
        .context("AUTH_FAILED: account devices are not registered")?;
    let roster: DeviceRoster = serde_json::from_slice(&object.value)?;
    Ok(serde_json::json!({"roster": roster, "object_version": object.version.to_string()}))
}
