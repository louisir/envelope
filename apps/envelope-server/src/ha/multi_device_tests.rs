use super::*;
use crate::storage::v2::{CommitDecision, DatabaseIdentity, PreparedOperation};
use envelope_core::{
    Identity,
    multidevice::{authorize_device, create_roster, generate_device},
};

const NOW: u64 = 1_791_388_800_000;
fn directory(
    root: &Identity,
    devices: &[(&Identity, DeviceCertificate)],
    version: u64,
    revoked: Vec<String>,
) -> DeviceRoster {
    create_roster(
        root,
        version,
        devices.iter().map(|(_, c)| c.clone()).collect(),
        revoked,
        NOW,
        NOW + 86_400_000,
    )
    .unwrap()
}
fn authorized(root: &Identity, id: &str) -> (Identity, DeviceCertificate) {
    let (identity, request) = generate_device(id.into(), id.into(), 1, NOW, 600).unwrap();
    let cert = authorize_device(root, &request, &request.challenge, NOW, NOW + 86_400_000).unwrap();
    (identity, cert)
}
async fn store() -> Result<V2Store> {
    let (_, root) = crate::test_workspace::reserve("ha-device-tests");
    let path = root.join("directory.sqlite3");
    V2Store::open(
        &path,
        DatabaseIdentity {
            cluster_id: "devices-test".into(),
            control_generation: 1,
            node_id: "s1".into(),
            node_incarnation: "disk-1".into(),
        },
    )
    .await
}
async fn apply(store: &V2Store, changes: Vec<ObjectChange>) -> Result<()> {
    let index = store.applied_index().await? + 1;
    let id = format!("directory-{index}");
    let operation = PreparedOperation {
        cluster_id: "devices-test".into(),
        control_generation: 1,
        config_epoch: 1,
        leader_term: 1,
        attempt_id: id.clone(),
        actor_id: "root".into(),
        operation_id: id.clone(),
        logical_hash: digest(id.as_bytes()),
        authorization: b"unit-test-verified-authorization".to_vec(),
        request_body: b"{}".to_vec(),
        changes,
    };
    let hash = store.prepare(&operation).await?;
    store
        .apply(&CommitDecision {
            cluster_id: "devices-test".into(),
            control_generation: 1,
            commit_index: index,
            attempt_id: id,
            payload_hash: hash,
            evidence: b"unit-test-verified-decision".to_vec(),
        })
        .await
}

#[tokio::test]
async fn public_directory_and_members_are_committed_together_and_revocation_is_per_device()
-> Result<()> {
    let store = store().await?;
    let root = Identity::generate("Alice");
    let a = authorized(&root, "android");
    let w = authorized(&root, "windows");
    let roster = directory(
        &root,
        &[(&a.0, a.1.clone()), (&w.0, w.1.clone())],
        1,
        vec![],
    );
    let changes = prepare_roster(
        &store,
        &PublishDeviceRosterBody {
            roster,
            expected_version: 0.into(),
        },
        &root.public,
        NOW,
    )
    .await?;
    ensure!(
        store
            .object(&roster_key(&root.public.key_id))
            .await?
            .is_none()
    );
    ensure!(
        registered_device_contact(&store, &w.0.public.key_id)
            .await?
            .is_none()
    );
    apply(&store, changes).await?;
    ensure!(device_contact(&store, &a.0.public.key_id, NOW).await? == Some(a.0.public.clone()));
    ensure!(device_contact(&store, &w.0.public.key_id, NOW).await? == Some(w.0.public.clone()));
    let by_device = lookup_roster(&store, "", &w.0.public.key_id).await?;
    ensure!(by_device["roster"]["root_contact"]["key_id"] == root.public.key_id);
    let revoked = directory(
        &root,
        &[(&a.0, a.1.clone())],
        2,
        vec![w.1.device_id.clone()],
    );
    apply(
        &store,
        prepare_roster(
            &store,
            &PublishDeviceRosterBody {
                roster: revoked,
                expected_version: 1.into(),
            },
            &root.public,
            NOW,
        )
        .await?,
    )
    .await?;
    ensure!(
        device_contact(&store, &w.0.public.key_id, NOW)
            .await
            .is_err()
    );
    ensure!(
        device_contact(&store, &a.0.public.key_id, NOW)
            .await?
            .is_some()
    );
    ensure!(
        registered_device_contact(&store, &w.0.public.key_id)
            .await?
            .is_some(),
        "revocation evidence was lost"
    );
    store.close().await;
    Ok(())
}

#[tokio::test]
async fn directory_rejects_rollback_missing_revocation_foreign_keys_and_stale_cas() -> Result<()> {
    let store = store().await?;
    let root = Identity::generate("Alice");
    let other = Identity::generate("Mallory");
    let a = authorized(&root, "android");
    let w = authorized(&root, "windows");
    let first = directory(
        &root,
        &[(&a.0, a.1.clone()), (&w.0, w.1.clone())],
        1,
        vec![],
    );
    apply(
        &store,
        prepare_roster(
            &store,
            &PublishDeviceRosterBody {
                roster: first.clone(),
                expected_version: 0.into(),
            },
            &root.public,
            NOW,
        )
        .await?,
    )
    .await?;
    ensure!(
        prepare_roster(
            &store,
            &PublishDeviceRosterBody {
                roster: first,
                expected_version: 1.into()
            },
            &root.public,
            NOW
        )
        .await
        .is_err()
    );
    let missing_revocation = directory(&root, &[(&a.0, a.1.clone())], 2, vec![]);
    ensure!(
        prepare_roster(
            &store,
            &PublishDeviceRosterBody {
                roster: missing_revocation,
                expected_version: 1.into()
            },
            &root.public,
            NOW
        )
        .await
        .is_err()
    );
    let valid = directory(
        &root,
        &[(&a.0, a.1.clone())],
        2,
        vec![w.1.device_id.clone()],
    );
    ensure!(
        prepare_roster(
            &store,
            &PublishDeviceRosterBody {
                roster: valid.clone(),
                expected_version: 0.into()
            },
            &root.public,
            NOW
        )
        .await
        .is_err()
    );
    ensure!(
        prepare_roster(
            &store,
            &PublishDeviceRosterBody {
                roster: valid,
                expected_version: 1.into()
            },
            &other.public,
            NOW
        )
        .await
        .is_err()
    );
    store.close().await;
    Ok(())
}

#[tokio::test]
async fn new_members_need_device_proof_and_roles_cannot_overlap() -> Result<()> {
    let store = store().await?;
    let root = Identity::generate("Alice");
    let (device, certificate) = authorized(&root, "alice-phone");
    let (second, next_certificate) = authorized(&device, "other-phone");
    let publish = |roster| PublishDeviceRosterBody {
        roster,
        expected_version: 0.into(),
    };
    let owner = publish(directory(&root, &[(&device, certificate.clone())], 1, vec![]));
    let other = publish(directory(&device, &[(&second, next_certificate)], 1, vec![]));

    let mut legacy = certificate;
    legacy.pairing_proof = None;
    let mut unsigned = serde_json::to_value(&legacy)?;
    unsigned.as_object_mut().unwrap().remove("signature");
    legacy.signature = envelope_core::sign_context_payload(
        &root,
        "envelope/multidevice/v1/device-certificate",
        &serde_json::to_vec(&unsigned)?,
    )?;
    let legacy = publish(directory(&root, &[(&device, legacy)], 1, vec![]));
    let rejection = prepare_roster(&store, &legacy, &root.public, NOW)
        .await
        .expect_err("root-only signature cannot claim a new device");
    ensure!(rejection.to_string().contains("signed pairing proof"));

    // Both prepares are valid in isolation. Whichever commits first must
    // make the opposite role invalid at the final check.
    let registration = prepare_roster(&store, &owner, &root.public, NOW).await?;
    let other_registration = prepare_roster(&store, &other, &device.public, NOW).await?;
    apply(&store, registration).await?;
    ensure!(check_key_roles(&store, &other.roster).await.is_err());
    ensure!(prepare_roster(&store, &other, &device.public, NOW).await.is_err());
    store.close().await;
    let reverse = self::store().await?;
    apply(&reverse, other_registration).await?;
    ensure!(check_key_roles(&reverse, &owner.roster).await.is_err());
    ensure!(prepare_roster(&reverse, &owner, &root.public, NOW).await.is_err());
    reverse.close().await;
    Ok(())
}

#[tokio::test]
async fn final_device_gate_rejects_prevalidated_requests_after_revocation_commits() -> Result<()> {
    use envelope_server_core::ha::{EnvelopeBinding, sha256_b64};
    let store = store().await?;
    let root = Identity::generate("Alice");
    let a = authorized(&root, "android");
    let w = authorized(&root, "windows");
    let initial = directory(
        &root,
        &[(&a.0, a.1.clone()), (&w.0, w.1.clone())],
        1,
        vec![],
    );
    apply(
        &store,
        prepare_roster(
            &store,
            &PublishDeviceRosterBody {
                roster: initial,
                expected_version: 0.into(),
            },
            &root.public,
            NOW,
        )
        .await?,
    )
    .await?;

    // RequestAuth signature verification occurs before this gate in the
    // coordinator. This fixture isolates its changing directory dependency.
    let auth = |actor: &str, kind: RequestKind| RequestAuth {
        protocol_version: 2,
        cluster_id: "devices-test".into(),
        control_generation: 1.into(),
        config_epoch: 1.into(),
        actor_id: actor.into(),
        operation_id: "in-flight-request".into(),
        nonce: "unit-test-nonce".into(),
        requested_at: NOW.into(),
        request_kind: kind,
        body_sha256: sha256_b64(b"gate-fixture"),
        signature: String::new(),
    };
    let store_request = auth(&a.0.public.key_id, RequestKind::StoreEnvelope);
    let mail = StoreEnvelopeBody {
        binding: EnvelopeBinding {
            operation_id: "in-flight-request".into(),
            sender_key_id: a.0.public.key_id.clone(),
            recipient_key_id: w.0.public.key_id.clone(),
            envelope_id: "device-envelope".into(),
            envelope_sha256: sha256_b64(b"opaque"),
            not_after: (NOW + 60_000).into(),
        },
        sender_contact: a.0.public.clone(),
        envelope_b64: envelope_core::encode_bytes(b"opaque"),
        created_at: NOW.into(),
    };
    let mail_body = serde_json::to_vec(&mail)?;
    let route_request = auth(&w.0.public.key_id, RequestKind::RegisterRoute);
    let make_route = |owner: &Identity, id: &str, version| -> Result<Vec<u8>> {
        let endpoint = envelope_core::create_device_endpoint_update(
            owner, id, "test-ticket", "session", version, 60)?;
        Ok(serde_json::to_vec(&RegisterRouteBody {
            owner_contact: owner.public.clone(), endpoint, expected_version: 0.into(),
        })?)
    };
    let route_body = make_route(&w.0, &w.1.device_id, 1)?;
    for bad in [
        make_route(&w.0, &a.1.device_id, 1)?,
        make_route(&w.0, &w.1.device_id, 2)?,
        make_route(&a.0, &a.1.device_id, 1)?,
    ] {
        ensure!(check_request_devices(&store, &route_request, &bad, NOW).await.is_err());
    }
    let pull_request = auth(&w.0.public.key_id, RequestKind::PullMailbox);
    check_request_devices(&store, &pull_request, b"{}", NOW).await?;
    let result_request = auth(&w.0.public.key_id, RequestKind::RecordResult);
    check_request_devices(&store, &store_request, &mail_body, NOW).await?;
    check_request_devices(&store, &route_request, &route_body, NOW).await?;
    check_request_devices(&store, &result_request, b"{}", NOW).await?;

    // The root's revocation commits while these previously valid requests
    // wait for a data replica or final control transaction.
    let revoked = directory(
        &root,
        &[(&a.0, a.1.clone())],
        2,
        vec![w.1.device_id.clone()],
    );
    let change = PublishDeviceRosterBody {
        roster: revoked.clone(),
        expected_version: 1.into(),
    };
    for linked in [&a.0.public, &w.0.public] {
        let result = prepare_roster(&store, &change, linked, NOW).await;
        ensure!(matches!(result, Err(ref e) if e.to_string().contains("roster owner mismatch")));
    }
    apply(
        &store,
        prepare_roster(
            &store,
            &PublishDeviceRosterBody {
                roster: revoked,
                expected_version: 1.into(),
            },
            &root.public,
            NOW,
        )
        .await?,
    )
    .await?;
    ensure!(
        check_request_devices(&store, &store_request, &mail_body, NOW)
            .await
            .is_err(),
        "old recipient certificate passed final StoreEnvelope gate"
    );
    ensure!(
        check_request_devices(&store, &route_request, &route_body, NOW)
            .await
            .is_err(),
        "revoked sender passed final route gate"
    );
    ensure!(
        check_request_devices(&store, &result_request, b"{}", NOW)
            .await
            .is_err(),
        "revoked recipient passed final result-inbox gate"
    );
    ensure!(
        check_request_devices(&store, &pull_request, b"{}", NOW).await.is_err(),
        "revoked recipient passed final pull gate"
    );
    let active_pull = auth(&a.0.public.key_id, RequestKind::PullMailbox);
    check_request_devices(&store, &active_pull, b"{}", NOW).await?;
    let refresh = auth(&a.0.public.key_id, RequestKind::RegisterRoute);
    let stale = make_route(&a.0, &a.1.device_id, 1)?;
    ensure!(check_request_devices(&store, &refresh, &stale, NOW).await.is_err());
    let current = make_route(&a.0, &a.1.device_id, 2)?;
    check_request_devices(&store, &refresh, &current, NOW).await?;
    let still_active = auth(&a.0.public.key_id, RequestKind::RecordResult);
    check_request_devices(&store, &still_active, b"{}", NOW).await?;
    store.close().await;
    Ok(())
}
