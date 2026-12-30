use super::*;
use envelope_core::multidevice::{self, DeviceCertificate, DeviceRoster, MultiDeviceEvent, RosterEntry};

pub(super) fn device(root: &Identity, id: &str, now: u64) -> Result<(Identity, DeviceCertificate)> {
    let (identity, pairing) = multidevice::generate_device(id.into(), id.into(), 1, now, 600)?;
    let certificate =
        multidevice::authorize_device(root, &pairing, &pairing.challenge, now, now + 86_400_000)?;
    Ok((identity, certificate))
}
pub(super) async fn publish(
    http: &reqwest::Client,
    node: &HttpNode,
    config: &ClusterConfigV2,
    root: &Identity,
    roster: &DeviceRoster,
    expected: u64,
) -> Result<Value> {
    let signed = request(
        config,
        root,
        RequestKind::PublishDeviceRoster,
        &format!("roster-{}", roster.roster_version),
        json!({"roster":roster,"expected_version":expected.to_string()}),
    )?;
    post(http, node, "accounts/devices", &signed).await
}
fn store_event_request(
    node: &HttpNode,
    sender: &(Identity, DeviceCertificate),
    sender_roster: &DeviceRoster,
    RosterEntry(recipient, recipient_roster): RosterEntry<'_>,
    event: &MultiDeviceEvent,
    counter: u64,
) -> Result<(SignedRequest, EnvelopeBinding)> {
    let sealed = multidevice::seal(
        &sender.0,
        RosterEntry(&sender.1, sender_roster),
        RosterEntry(recipient, recipient_roster),
        event,
        counter,
        now_ms(),
    )?;
    let ciphertext =
        envelope_core::decode_bytes(sealed["envelope_b64"].as_str().unwrap(), "ciphertext")?;
    let binding = EnvelopeBinding {
        operation_id: format!("send-{}-{}", event.logical_message_id, recipient.device_id),
        sender_key_id: sender.0.public.key_id.clone(),
        recipient_key_id: recipient.device_contact.key_id.clone(),
        envelope_id: sealed["envelope_id"].as_str().unwrap().into(),
        envelope_sha256: sha256_b64(&ciphertext),
        not_after: (now_ms() + 60_000).into(),
    };
    let signed = request(
        &node.coordinator.config,
        &sender.0,
        RequestKind::StoreEnvelope,
        &binding.operation_id,
        json!({"binding":binding,"sender_contact":sender.0.public,"envelope_b64":sealed["envelope_b64"],
            "created_at":now_ms().to_string()}),
    )?;
    Ok((signed, binding))
}
async fn store_event(
    http: &reqwest::Client,
    node: &HttpNode,
    sender: &(Identity, DeviceCertificate),
    sender_roster: &DeviceRoster,
    recipient: RosterEntry<'_>,
    event: &MultiDeviceEvent,
    counter: u64,
) -> Result<EnvelopeBinding> {
    let (signed, binding) =
        store_event_request(node, sender, sender_roster, recipient, event, counter)?;
    let receipt: CommitReceipt =
        serde_json::from_value(post(http, node, "envelopes", &signed).await?)?;
    ensure!(
        receipt.storage_state == StorageState::Replicated,
        "device delivery was not replicated"
    );
    Ok(binding)
}
async fn pull(
    http: &reqwest::Client,
    node: &HttpNode,
    config: &ClusterConfigV2,
    recipient: &Identity,
) -> Result<PullMailboxResponseV2> {
    let signed = request(
        config,
        recipient,
        RequestKind::PullMailbox,
        "device-pull",
        json!({"limit":50,"cursor":null}),
    )?;
    serde_json::from_value(
        post(
            http,
            node,
            &format!("mailbox/{}/pull", recipient.public.key_id),
            &signed,
        )
        .await?,
    )
    .map_err(Into::into)
}
async fn wait_for_change(
    http: &reqwest::Client,
    node: &HttpNode,
    actor: &Identity,
    revision: &str,
    wait_ms: u64,
) -> Result<Value> {
    let signed = request(
        &node.coordinator.config,
        actor,
        RequestKind::PullMailbox,
        "wait-for-mail",
        json!({"revision":revision, "wait_ms":wait_ms}),
    )?;
    post(http, node, &format!("mailbox/{}/wait", actor.public.key_id), &signed).await
}

async fn delivered(
    http: &reqwest::Client,
    node: &HttpNode,
    config: &ClusterConfigV2,
    recipient: &Identity,
    binding: &EnvelopeBinding,
) -> Result<()> {
    let signed = signed_delivery(config, recipient, binding)?;
    post(http, node, &format!("mailbox/{}/results", recipient.public.key_id), &signed).await?;
    Ok(())
}

fn signed_delivery(
    config: &ClusterConfigV2,
    recipient: &Identity,
    binding: &EnvelopeBinding,
) -> Result<SignedRequest> {
    let mut result = RecipientResult {
        version: 2,
        sender_key_id: binding.sender_key_id.clone(),
        recipient_key_id: binding.recipient_key_id.clone(),
        envelope_id: binding.envelope_id.clone(),
        envelope_sha256: binding.envelope_sha256.clone(),
        outcome: RecipientOutcome::Delivered,
        reason_code: String::new(),
        received_at: now_ms().into(),
        result_id: format!("result-{}", binding.envelope_id),
        result_sequence: 1.into(),
        signature: String::new(),
    };
    result.sign(&recipient.signing_secret)?;
    request(
        config,
        recipient,
        RequestKind::RecordResult,
        &result.result_id,
        json!({"result":result,"recipient_contact":recipient.public}),
    )
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
#[ignore = "requires ETCD_BIN; owns isolated three-member etcd and two HA HTTP/SQLite nodes"]
async fn independent_devices_offline_catchup_self_mirror_and_revocation() -> Result<()> {
    exercise_devices(DeviceCase::Delivery).await
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
#[ignore = "requires ETCD_BIN; owns isolated three-member etcd and two HA HTTP/SQLite nodes"]
async fn first_sender_contact_concurrent_store() -> Result<()> {
    exercise_devices(DeviceCase::FirstContact).await
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
#[ignore = "requires ETCD_BIN; concurrent result writers and an identical in-flight retry"]
async fn concurrent_receipts_and_replay() -> Result<()> {
    exercise_devices(DeviceCase::ConcurrentReceipts).await
}

#[cfg(not(debug_assertions))]
#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
#[ignore = "requires ETCD_BIN and optimized build; isolated HTTP timing, not phone or UI evidence"]
async fn foreground_wake_latency() -> Result<()> {
    exercise_devices(DeviceCase::WakeLatency).await
}

#[path = "roster_recovery.rs"]
mod roster_recovery;

#[derive(PartialEq)]
enum DeviceCase {
    RosterRace,
    Delivery,
    ConcurrentReceipts,
    FirstContact,
    WakeLatency,
}

async fn verify_first_contact(
    http: &reqwest::Client,
    leader: &HttpNode,
    follower: &HttpNode,
    admin: &Identity,
    sender: &Identity,
    requests: [(SignedRequest, EnvelopeBinding); 3],
) -> Result<()> {
    use envelope_server::ha::business;
    let c = &leader.coordinator;
    let before = finish_replication(leader, follower).await?;
    let contact = business::contact_key(&sender.public.key_id);
    ensure!(c.store.object(&contact).await?.is_none());

    // Reproduce the competing change sets without registering any attempts.
    // Each valid request has a different mailbox key but needs the same CAS.
    let mut mailboxes = std::collections::BTreeSet::new();
    for (signed, binding) in &requests {
        let body = signed.decoded_body(12 * 1024 * 1024)?;
        let (_, changes) = business::prepare_changes(
            &c.store, &c.config, &signed.auth, &body, &binding.operation_id, now_ms(),
        ).await?;
        ensure!(changes.len() == 2 && changes[0].key == business::mail_key(binding)?);
        ensure!(mailboxes.insert(changes[0].key.clone()));
        ensure!(changes[1].key == contact && changes[1].expected_version == 0);
    }
    println!("Cold proposals: 3 distinct mailbox keys, 3 creations of one sender contact at expected_version=0");

    // Dispatch all three before collecting any outcome. No retry, manual
    // contact registration or conversion of a staged response into success.
    let endpoint = format!("{}/v2/envelopes", leader.url);
    let send = |index: usize| http.post(&endpoint).json(&requests[index].0).send();
    let (a, b, mirror) = tokio::join!(send(0), send(1), send(2));
    let mut outcomes = Vec::new();
    let mut bodies = Vec::new();
    for response in [a?, b?, mirror?] {
        let status = response.status().as_u16();
        let body = response.json::<Value>().await?;
        outcomes.push((status, body["code"].as_str().unwrap_or_default().to_owned()));
        bodies.push(body);
    }
    println!("First three device stores (status, error code): {outcomes:?}");
    ensure!(outcomes.iter().all(|(status, _)| *status == 200), "first store failed: {outcomes:?}");
    let after = finish_replication(leader, follower).await?;
    ensure!(after == before + 3);
    let mut receipts = Vec::new();
    let mut indexes = std::collections::BTreeSet::new();
    for (body, (_, binding)) in bodies.into_iter().zip(&requests) {
        let receipt: CommitReceipt = serde_json::from_value(body)?;
        receipt.verify_with_history(&c.config, &admin.public.signing_public, binding)?;
        ensure!(receipt.storage_state == StorageState::Replicated && receipt.replica_evidence.len() == 2);
        let index = receipt.commit_index.context("missing commit")?.0;
        ensure!(index > before && index <= after && indexes.insert(index));
        receipts.push(receipt);
    }
    for node in [leader, follower] {
        let store = &node.coordinator.store;
        let stored = store.object(&contact).await?.context("sender contact missing")?;
        ensure!(stored.version == 1 && serde_json::from_slice::<envelope_core::Contact>(&stored.value)? == sender.public);
        let mut contact_writes = 0;
        for (receipt, (_, binding)) in receipts.iter().zip(&requests) {
            let op = store.prepared_operation(&receipt.replica_evidence[0].attempt_id).await?
                .context("committed prepare missing")?;
            ensure!(op.logical_hash == binding.logical_hash()?);
            let mail = store.object(&business::mail_key(binding)?).await?.context("mail missing")?;
            ensure!(mail.version == 1 && serde_json::from_slice::<business::MailRecord>(&mail.value)?.binding == *binding);
            contact_writes += op.changes.iter().filter(|change| change.key == contact).count();
        }
        ensure!(contact_writes == 1, "expected one contact creation");
    }

    // Existing IDs remain immutable. An exact replay is idempotent, while a
    // differently bound, correctly signed request must still return 409.
    let (original, binding) = &requests[0];
    let same: CommitReceipt = serde_json::from_value(post(http, leader, "envelopes", original).await?)?;
    same.verify_with_history(&c.config, &admin.public.signing_public, binding)?;
    ensure!(same.commit_index == receipts[0].commit_index);
    let mut changed: Value = serde_json::from_slice(&original.decoded_body(12 * 1024 * 1024)?)?;
    changed["binding"]["not_after"] = json!((binding.not_after.0 + 1).to_string());
    let conflict = request(&c.config, sender, RequestKind::StoreEnvelope, &binding.operation_id, changed)?;
    let response = http.post(&endpoint).json(&conflict).send().await?;
    ensure!(response.status() == reqwest::StatusCode::CONFLICT);
    ensure!(response.json::<Value>().await?["code"] == "ID_CONFLICT");
    ensure!(finish_replication(leader, follower).await? == after);
    println!("Verified head {before}->{after}, 3 double-signed receipts, one contact creation per replica, exact replay and 409 ID_CONFLICT");
    Ok(())
}

async fn exercise_devices(case: DeviceCase) -> Result<()> {
    let etcd = EtcdCluster::start()?;
    let admin = Identity::generate("administrator");
    let key1 = Identity::generate("node1");
    let key2 = Identity::generate("node2");
    let mut config = ClusterConfigV2 {
        protocol_version: 2,
        cluster_id: format!(
            "devices-{}",
            etcd.root.file_name().unwrap().to_string_lossy()
        ),
        control_generation: 1.into(),
        config_epoch: 1.into(),
        business_nodes: vec![
            BusinessNode {
                node_id: "S1".into(),
                public_url: "https://s1.example.test/".into(),
                signing_public: key1.public.signing_public.clone(),
                node_incarnation: "S1-disk-1".into(),
            },
            BusinessNode {
                node_id: "S2".into(),
                public_url: "https://s2.example.test/".into(),
                signing_public: key2.public.signing_public.clone(),
                node_incarnation: "S2-disk-1".into(),
            },
        ],
        control_node_ids: vec!["Q".into(), "S1".into(), "S2".into()],
        issued_at: (now_ms() - 1000).into(),
        not_after: (now_ms() + 3_600_000).into(),
        signature: String::new(),
    };
    config.sign(&admin.signing_secret)?;
    let [s1, s2] = serve_pair(&etcd, &config, &admin, [&key1, &key2], Default::default()).await?;
    let session = Arc::new(
        s1.coordinator
            .control
            .try_acquire("S1", "S1-disk-1", "devices-session-000000001")
            .await?
            .context("initial leader missing")?,
    );
    *s1.coordinator.session.write().await = Some(session.clone());
    ensure!(
        s1.coordinator
            .control
            .publish_ready(&session, 0, ServiceMode::Normal)
            .await?,
        "initial readiness"
    );
    let http = reqwest::Client::builder()
        .no_proxy()
        .timeout(Duration::from_secs(12))
        .build()?;
    if case == DeviceCase::RosterRace {
        return roster_recovery::exercise(&http, &s1, &s2, &config, &etcd.root).await;
    }
    let now = now_ms();
    let alice = Identity::generate("Alice");
    let bob = Identity::generate("Bob");
    let alice_a = device(&alice, "alice-android", now)?;
    let alice_w = device(&alice, "alice-windows", now)?;
    let bob_a = device(&bob, "bob-android", now)?;
    let bob_w = device(&bob, "bob-windows", now)?;
    let alice_roster = multidevice::create_roster(
        &alice,
        1,
        vec![alice_a.1.clone(), alice_w.1.clone()],
        vec![],
        now,
        now + 86_400_000,
    )?;
    let bob_roster = multidevice::create_roster(
        &bob,
        1,
        vec![bob_a.1.clone(), bob_w.1.clone()],
        vec![],
        now,
        now + 86_400_000,
    )?;
    publish(&http, &s1, &config, &alice, &alice_roster, 0).await?;
    publish(&http, &s1, &config, &bob, &bob_roster, 0).await?;
    // Mailbox-only devices authenticate through the committed directory.
    // None has posted a peer-to-peer endpoint or sent another request yet.
    let query = request(
        &config,
        &bob_w.0,
        RequestKind::LookupDeviceRoster,
        "device-directory",
        json!({"device_key_id":alice_w.0.public.key_id}),
    )?;
    let lookup = post(&http, &s1, "accounts/devices/lookup", &query).await?;
    ensure!(
        lookup["roster"]["root_contact"]["key_id"] == alice.public.key_id,
        "device index lost account identity"
    );
    let unknown = request(
        &config,
        &bob_w.0,
        RequestKind::LookupDeviceRoster,
        "unknown-device-directory",
        json!({"device_key_id":Identity::generate("unknown device").public.key_id}),
    )?;
    let response = http
        .post(format!("{}/v2/accounts/devices/lookup", s1.url))
        .json(&unknown)
        .send()
        .await?;
    ensure!(response.status() == reqwest::StatusCode::FORBIDDEN);
    ensure!(
        response.json::<Value>().await?["reason"] == "UNKNOWN_DEVICE",
        "unknown sender must be distinguishable from a transient lookup failure"
    );
    let mut accounts = [alice.public.key_id.as_str(), bob.public.key_id.as_str()];
    accounts.sort_unstable();
    let event = MultiDeviceEvent {
        version: 1,
        logical_message_id: "one-logical-message".into(),
        conversation_id: format!("account:{}:{}", accounts[0], accounts[1]),
        sender_account_id: alice.public.key_id.clone(),
        recipient_account_id: bob.public.key_id.clone(),
        sender_device_id: alice_a.1.device_id.clone(),
        sender_device_generation: 1,
        event_kind: "chat_text".into(),
        created_at_unix_ms: now,
        payload: json!({"text":"independent delivery","peer_account_contact":bob.public}),
    };
    if case == DeviceCase::ConcurrentReceipts {
        let mut signed = Vec::new();
        for (device, roster) in [(&bob_a, &bob_roster), (&bob_w, &bob_roster), (&alice_w, &alice_roster)] {
            let binding = store_event(&http, &s1, &alice_a, &alice_roster,
                RosterEntry(&device.1, roster), &event, signed.len() as u64 + 1).await?;
            signed.push(signed_delivery(&config, &device.0, &binding)?);
        }
        let before = finish_replication(&s1, &s2).await?;
        let c = &s1.coordinator;
        // A duplicate of an in-flight operation must observe the same decision,
        // even while the other two devices commit unrelated results.
        let (a, b, mirror, retry) = tokio::join!(
            c.record_result(&signed[0]), c.record_result(&signed[1]),
            c.record_result(&signed[2]), c.record_result(&signed[0]),
        );
        println!("Concurrent receipt outcomes: {a:?} {b:?} {mirror:?} {retry:?}");
        let results = [a?, b?, mirror?];
        ensure!(results[0] == retry?);
        for (result, request) in results.iter().zip(&signed) {
            ensure!(result["status"] == "replicated" && c.record_result(request).await? == *result);
        }
        ensure!(finish_replication(&s1, &s2).await? == before + 3);
        ensure!(c.control.read_prefix("result_inbox").await?.len() == 3);
        return Ok(());
    }
    if case == DeviceCase::FirstContact {
        let mut outgoing = event;
        outgoing.sender_device_id = alice_w.1.device_id.clone();
        let seal = |target: RosterEntry<'_>, counter| {
            store_event_request(&s1, &alice_w, &alice_roster, target, &outgoing, counter)
        };
        return verify_first_contact(
            &http, &s1, &s2, &admin, &alice_w.0,
            [
                seal(RosterEntry(&bob_a.1, &bob_roster), 1)?,
                seal(RosterEntry(&bob_w.1, &bob_roster), 2)?,
                seal(RosterEntry(&alice_a.1, &alice_roster), 3)?,
            ],
        ).await;
    }
    let first = wait_for_change(&http, &s1, &bob_a.0, "", 4500).await?;
    ensure!(first["changed"] == true && first["protocol_version"] == 2);
    let before = first["revision"].as_str().context("missing wake token")?;
    ensure!(wait_for_change(&http, &s1, &bob_a.0, before, 30).await?["changed"] == false);
    if case == DeviceCase::WakeLatency {
        // Each source addresses a different independently authorized device.
        // Includes real sealing, two SQLite replicas, an etcd majority, signed
        // wait, pull and decryption. No device disk, rendering or WAN in scope.
        let mut samples = Vec::new();
        for (source, sender, from, recipient, to) in [
            ("U-A", &alice_a, &alice_roster, &bob_w, &bob_roster),
            ("V-W", &bob_w, &bob_roster, &alice_a, &alice_roster),
            ("U-W", &alice_w, &alice_roster, &bob_a, &bob_roster),
            ("V-A", &bob_a, &bob_roster, &alice_w, &alice_roster),
        ] {
            let mut hint = wait_for_change(&http, &s1, &recipient.0, "", 4500).await?;
            for counter in 1..=25 {
                let mut message = event.clone();
                message.logical_message_id = format!("wake-{source}-{counter:04}");
                message.sender_account_id = from.root_contact.key_id.clone();
                message.recipient_account_id = to.root_contact.key_id.clone();
                message.sender_device_id = sender.1.device_id.clone();
                message.payload["peer_account_contact"] = json!(to.root_contact);
                message.created_at_unix_ms = now_ms();
                let token = hint["revision"].as_str().context("missing wake token")?;
                let started = std::time::Instant::now();
                let (next, binding) = tokio::try_join!(
                    wait_for_change(&http, &s1, &recipient.0, token, 4500),
                    store_event(&http, &s1, sender, from, RosterEntry(&recipient.1, to), &message, counter)
                )?;
                let wake_ms = started.elapsed().as_millis();
                ensure!(next["changed"] == true && next["revision"] != token, "missed wake");
                hint = next;
                let items = pull(&http, &s1, &config, &recipient.0).await?.items;
                ensure!(items.len() == 1 && items[0].binding == binding, "unexpected mailbox");
                let opened = multidevice::open(&recipient.0, RosterEntry(&recipient.1, to),
                    RosterEntry(&sender.1, from), &items[0].envelope_b64, now_ms())?;
                ensure!(opened["event"]["logical_message_id"] == message.logical_message_id);
                ensure!(opened["event"]["payload"] == message.payload);
                let open_ms = started.elapsed().as_millis();
                delivered(&http, &s1, &config, &recipient.0, &binding).await?;
                samples.push(json!({"source":source, "sample":counter, "write_and_wake_ms":wake_ms,
                    "open_ms":open_ms, "with_receipt_ms":started.elapsed().as_millis()}));
            }
        }
        let head = finish_replication(&s1, &s2).await?;
        let mut times:Vec<_> = samples.iter().map(|v|v["open_ms"].as_u64().unwrap()).collect();
        times.sort_unstable();
        let report = json!({"scope":"loopback_single_destination", "app_device_acceptance":false,
            "both_applied_head":head, "p50_ms":times[49], "p95_ms":times[94], "max_ms":times[99],
            "samples":samples});
        let output = etcd.root.join("wake-latency.json");
        std::fs::write(&output, serde_json::to_vec_pretty(&report)?)?;
        println!("Loopback 100 verified messages p50={} ms p95={} ms max={} ms; {}",
            times[49], times[94], times[99], output.display());
        ensure!(times[94] <= 1000, "loopback itself exceeds the foreground budget");
        return Ok(());
    }
    let send_start = std::time::Instant::now();
    let (wake, a_binding) = tokio::try_join!(
        wait_for_change(&http, &s1, &bob_a.0, before, 4500),
        store_event(
            &http,
            &s1,
            &alice_a,
            &alice_roster,
            RosterEntry(&bob_a.1, &bob_roster),
            &event,
            1,
        )
    )?;
    let send_wake_ms = send_start.elapsed().as_millis();
    ensure!(wake["changed"] == true && wake["revision"] != before);
    ensure!(wake.as_object().is_some_and(|v|v.len()==3), "unexpected data in hint");
    let w_binding = store_event(
        &http,
        &s1,
        &alice_a,
        &alice_roster,
        RosterEntry(&bob_w.1, &bob_roster),
        &event,
        2,
    )
    .await?;
    store_event(
        &http,
        &s1,
        &alice_a,
        &alice_roster,
        RosterEntry(&alice_w.1, &alice_roster),
        &event,
        3,
    )
    .await?;
    let a_items = pull(&http, &s1, &config, &bob_a.0).await?;
    ensure!(a_items.items.len() == 1, "Android mailbox mismatch");
    let opened = multidevice::open(
        &bob_a.0,
        RosterEntry(&bob_a.1, &bob_roster),
        RosterEntry(&alice_a.1, &alice_roster),
        &a_items.items[0].envelope_b64,
        now_ms(),
    )?;
    ensure!(opened["event"]["payload"]["text"] == "independent delivery");
    let sender = wait_for_change(&http, &s1, &alice_a.0, "", 4500).await?;
    let sender_token = sender["revision"].as_str().context("missing sender wake token")?;
    let ack_start = std::time::Instant::now();
    let (ack, ()) = tokio::try_join!(
        wait_for_change(&http, &s1, &alice_a.0, sender_token, 4500),
        delivered(&http, &s1, &config, &bob_a.0, &a_binding)
    )?;
    let ack_wake_ms = ack_start.elapsed().as_millis();
    ensure!(ack["changed"] == true && ack["revision"] != sender_token);
    eprintln!("isolated HTTP write + wake {send_wake_ms} ms, result + wake {ack_wake_ms} ms");
    ensure!(
        pull(&http, &s1, &config, &bob_a.0).await?.items.is_empty(),
        "Android result not applied"
    );
    // Windows has never pulled. Android's confirmed result cannot terminate
    // Windows' independently addressed delivery.
    let w_items = pull(&http, &s1, &config, &bob_w.0).await?;
    ensure!(
        w_items.items.len() == 1 && w_items.items[0].binding == w_binding,
        "Android ACK swallowed Windows offline delivery"
    );
    multidevice::open(
        &bob_w.0,
        RosterEntry(&bob_w.1, &bob_roster),
        RosterEntry(&alice_a.1, &alice_roster),
        &w_items.items[0].envelope_b64,
        now_ms(),
    )?;
    let mirrors = pull(&http, &s1, &config, &alice_w.0).await?;
    let mirrored = multidevice::open(
        &alice_w.0,
        RosterEntry(&alice_w.1, &alice_roster),
        RosterEntry(&alice_a.1, &alice_roster),
        &mirrors.items[0].envelope_b64,
        now_ms(),
    )?;
    ensure!(
        mirrored["event"]["logical_message_id"] == event.logical_message_id,
        "self mirror changed logical identity"
    );
    let mut from_w = event.clone();
    from_w.logical_message_id = "windows-independent-send".into();
    from_w.sender_device_id = alice_w.1.device_id.clone();
    store_event(
        &http,
        &s1,
        &alice_w,
        &alice_roster,
        RosterEntry(&bob_w.1, &bob_roster),
        &from_w,
        1,
    )
    .await?;
    // Exercise the separate route path too. A ticket registered while this
    // device was active must disappear from discovery when it is revoked.
    let route_request = |actor: &Identity, device_id: &str, version, expected, op: &str| {
        let endpoint = create_device_endpoint_update(actor, device_id, "test-ticket", "test-session", version, 1800)?;
        request(&config, actor, RequestKind::RegisterRoute, op,
            json!({"owner_contact":actor.public,"endpoint":endpoint,"expected_version":format!("{expected}")}))
    };
    let lookup = |actor: &Identity, id: &str, op: &str| {
        request(&config, &bob_w.0, RequestKind::LookupRoute, op,
            json!({"owner_key_id":actor.public.key_id,"device_id":id}))
    };
    // All three notices have valid endpoint signatures. A device key may
    // advertise only the certificate and directory version that own it.
    for (id, version, op) in [
        (&alice_a.1.device_id, 1, "wrong-sibling-id"),
        (&alice_w.1.device_id, 2, "wrong-version"),
    ] {
        let bad = route_request(&alice_w.0, id, version, 0, op)?;
        let response = http.post(format!("{}/v2/devices/register", s1.url))
            .json(&bad).send().await?;
        ensure!(response.status() == reqwest::StatusCode::FORBIDDEN,
            "invalid route {op} returned {}", response.status());
    }
    for (identity, cert) in [&alice_w, &alice_a] {
        let signed = route_request(identity, &cert.device_id, 1, 0, "route-active")?;
        post(&http, &s1, "devices/register", &signed).await?;
        let query = lookup(identity, &cert.device_id, &format!("lookup-{}", cert.device_id))?;
        let result = post(&http, &s1, "routes/lookup", &query).await?;
        let endpoint: envelope_core::DeviceEndpointUpdate = serde_json::from_value(result["endpoint"].clone())?;
        envelope_core::verify_device_endpoint_update(&identity.public, &endpoint)?;
        ensure!(endpoint.device_id == cert.device_id && endpoint.device_list_version == 1);
    }
    // Record a valid receipt through the control majority while the data
    // peer is unavailable, then revoke the receiving device.
    let (short,mut binding,_)=store_request(&config,&bob_w.0,&alice_w.0,200)?;
    binding.not_after=(now_ms()+5000).into();
    let mut body:Value=serde_json::from_slice(&short.decoded_body(12*1024*1024)?)?;
    body["binding"]=json!(binding);
    let short=request(&config,&bob_w.0,RequestKind::StoreEnvelope,&binding.operation_id,body)?;
    post(&http,&s1,"envelopes",&short).await?;
    let delivery=super::quota::receipt(&config,&alice_w.0,&binding,RecipientOutcome::Delivered,1)?;
    let unused=std::net::TcpListener::bind("127.0.0.1:0")?;
    let unavailable=format!("http://{}",unused.local_addr()?);
    drop(unused);
    let degraded=Coordinator::new(config.clone(),"S1".into(),s1.coordinator.store.clone(),
        s1.coordinator.control.clone(),http.clone(),unavailable,key1.signing_secret.clone())?;
    *degraded.session.write().await=Some(session.clone());
    ensure!(degraded.record_result(&delivery).await?["status"]=="staged_single");
    // Queue real ciphertext while both rosters are valid. Only submit after
    // the directory has changed. A healthy sibling must remain reachable.
    let mut queued = event.clone();
    queued.logical_message_id = "offline-before-revoke".into();
    queued.sender_device_id = bob_w.1.device_id.clone();
    queued.sender_account_id = bob.public.key_id.clone();
    queued.recipient_account_id = alice.public.key_id.clone();
    queued.payload = json!({"text":"queued","peer_account_contact":alice.public});
    let queue = |cert: &DeviceCertificate, counter| {
        store_event_request(&s1, &bob_w, &bob_roster,
            RosterEntry(cert, &alice_roster), &queued, counter)
    };
    let stale_recipient = queue(&alice_w.1, 300)?;
    let (valid, live_binding) = queue(&alice_a.1, 301)?;
    from_w.logical_message_id = "offline-from-revoked".into();
    let stale_sender = store_event_request(&s1, &alice_w, &alice_roster,
        RosterEntry(&bob_w.1, &bob_roster), &from_w, 302)?;
    let revoked = multidevice::create_roster(
        &alice,
        2,
        vec![alice_a.1.clone()],
        vec![alice_w.1.device_id.clone()],
        now_ms(),
        now + 86_400_000,
    )?;
    let old = wait_for_change(&http, &s1, &alice_w.0, "", 4500).await?;
    let old_token = old["revision"].as_str().context("missing device wake token")?;
    let (waiting, revoked_result) = tokio::join!(
        wait_for_change(&http, &s1, &alice_w.0, old_token, 1500),
        async {
            tokio::time::sleep(Duration::from_millis(80)).await;
            publish(&http, &s1, &config, &alice, &revoked, 1).await
        }
    );
    revoked_result?;
    ensure!(waiting.unwrap_err().to_string().contains("403"), "wait survived device revocation");
    let rejected = [stale_recipient, stale_sender];
    for (signed, _) in &rejected {
        let response = http.post(format!("{}/v2/envelopes", s1.url))
            .json(signed).send().await?;
        ensure!(response.status() == reqwest::StatusCode::FORBIDDEN,
            "queued store across revocation: {}", response.status());
    }
    let accepted: CommitReceipt = serde_json::from_value(
        post(&http, &s1, "envelopes", &valid).await?)?;
    ensure!(accepted.storage_state == StorageState::Replicated);
    ensure!(s1.coordinator.record_result(&delivery).await.is_err());
    tokio::time::sleep(Duration::from_millis(binding.not_after.0.saturating_sub(now_ms())+50)).await;
    s1.coordinator.expire_due("",100).await?;
    let mail_key=envelope_server::ha::business::mail_key(&binding)?;
    let mail=s1.coordinator.store.object(&mail_key).await?.context("missing final record")?;
    let record:envelope_server::ha::business::MailRecord=serde_json::from_slice(&mail.value)?;
    ensure!(mail.terminal && !record.expired && record.result.is_some_and(|r|r.outcome==RecipientOutcome::Delivered),
        "revocation erased an earlier accepted result or blocked terminal reconciliation");
    let ledger=format!("quota/{}",sha256_b64(mail_key.as_bytes()));
    let quotas=s1.coordinator.control.snapshot(&[&ledger]).await?;
    ensure!(serde_json::from_slice::<Value>(&quotas.entries[&ledger].value)?["released"]==true);
    let denied = request(
        &config,
        &alice_w.0,
        RequestKind::PullMailbox,
        "revoked-pull",
        json!({"limit":50,"cursor":null}),
    )?;
    let response = http
        .post(format!(
            "{}/v2/mailbox/{}/pull",
            s1.url, alice_w.0.public.key_id
        ))
        .json(&denied)
        .send()
        .await?;
    ensure!(
        response.status() == reqwest::StatusCode::FORBIDDEN,
        "revoked device can still access its mailbox"
    );
    let old_route = request(
        &config,
        &bob_w.0,
        RequestKind::LookupRoute,
        "lookup-revoked-route",
        json!({"owner_key_id": alice_w.0.public.key_id, "device_id":alice_w.1.device_id}),
    )?;
    let response = http
        .post(format!("{}/v2/routes/lookup", s1.url))
        .json(&old_route)
        .send()
        .await?;
    ensure!(
        response.status() == reqwest::StatusCode::FORBIDDEN,
        "route for revoked device remained discoverable"
    );
    // A still-active device must refresh its announcement after the roster
    // advances. Preserve the object version needed for a conditional rewrite.
    let stale = lookup(&alice_a.0, &alice_a.1.device_id, "lookup-after-directory-change")?;
    let result = post(&http, &s1, "routes/lookup", &stale).await?;
    ensure!(result.get("endpoint") == Some(&Value::Null) && result["object_version"] == "1",
        "old roster ticket remained visible or lost object version");
    let stale_write = route_request(&alice_a.0, &alice_a.1.device_id, 1, 1, "route-old-version")?;
    let denied = http.post(format!("{}/v2/devices/register", s1.url))
        .json(&stale_write).send().await?;
    ensure!(denied.status() == reqwest::StatusCode::FORBIDDEN, "stale registration accepted");
    let refresh = route_request(&alice_a.0, &alice_a.1.device_id, 2, 1, "route-refresh")?;
    post(&http, &s1, "devices/register", &refresh).await?;
    let updated = lookup(&alice_a.0, &alice_a.1.device_id, "lookup-refreshed")?;
    let result = post(&http, &s1, "routes/lookup", &updated).await?;
    ensure!(result["endpoint"]["device_list_version"] == 2 && result["object_version"] == "2");
    let head=finish_replication(&s1,&s2).await?;
    for node in [&s1, &s2] {
        for (_, blocked) in &rejected {
            let key = envelope_server::ha::business::mail_key(blocked)?;
            ensure!(node.coordinator.store.object(&key).await?.is_none(),
                "rejected device envelope reached a replica");
        }
        let key = envelope_server::ha::business::mail_key(&live_binding)?;
        let row = node.coordinator.store.object(&key).await?.context("healthy sibling missed mail")?;
        let record: envelope_server::ha::business::MailRecord = serde_json::from_slice(&row.value)?;
        ensure!(json!(record.binding) == json!(live_binding), "sibling binding changed");
    }
    let replicated = s2
        .coordinator
        .store
        .object(&envelope_server::ha::multi_device::roster_key(
            &alice.public.key_id,
        ))
        .await?
        .context("standby directory missing")?;
    ensure!(replicated.version == 2, "standby missed device revocation");

    // Hand over only after both replicas have applied the revocation. Check
    // the same membership decisions on both stores and continue live traffic.
    s1.coordinator.control.release(&session).await?;
    let next = Arc::new(
        s2.coordinator.control
            .try_acquire("S2", "S2-disk-1", "devices-session-000000002")
            .await?
            .context("standby did not acquire leadership")?,
    );
    ensure!(next.term > session.term, "handover did not advance term");
    *s2.coordinator.session.write().await = Some(next.clone());
    ensure!(s2.coordinator.control.publish_ready(&next, head, ServiceMode::Normal).await?);
    for node in [&s1, &s2] {
        let store = &node.coordinator.store;
        let former = envelope_server::ha::multi_device::device_contact(
            store, &alice_w.0.public.key_id, now_ms(),
        ).await;
        ensure!(matches!(former, Err(ref e) if e.to_string().contains("device revoked")));
        let active = envelope_server::ha::multi_device::device_contact(
            store, &alice_a.0.public.key_id, now_ms(),
        ).await?;
        ensure!(active.as_ref() == Some(&alice_a.0.public));
    }
    let pending = pull(&http, &s2, &config, &alice_a.0).await?;
    ensure!(pending.items.iter().filter(|item| item.binding == live_binding).count() == 1);
    delivered(&http, &s2, &config, &alice_a.0, &live_binding).await?;
    queued.logical_message_id = "healthy-after-handover".into();
    let fresh = store_event(
        &http, &s2, &bob_w, &bob_roster, RosterEntry(&alice_a.1, &revoked), &queued, 303,
    ).await?;
    let inbox = pull(&http, &s2, &config, &alice_a.0).await?;
    ensure!(inbox.items.iter().all(|item| item.binding != live_binding));
    ensure!(inbox.items.iter().filter(|item| item.binding == fresh).count() == 1);
    delivered(&http, &s2, &config, &alice_a.0, &fresh).await?;
    let final_head = finish_replication(&s2, &s1).await?;
    ensure!(final_head > head, "no post-handover commits");
    println!("Device revocation retained on both replicas, pending and fresh deliveries completed after handover {head}->{final_head}");
    std::fs::write(
        etcd.root.join("multi-device-verified.json"),
        serde_json::to_vec_pretty(&json!({
        "both_applied_head":final_head,"before_handover":head,"revocation_after_handover":true,
        "independent_device_mailboxes":true,"mailbox_without_route":true,
        "android_ack_preserves_windows_delivery":true,"self_mirror_logical_id":true,
        "windows_sends_with_only_own_key":true,"revocation_denied":true,"route_certificate_bound":true,"route_refresh_after_roster_change":true,"revocation_replicated":true,
        "queued_revoked_sender_and_recipient_forbidden":true,"queued_active_sibling_replicated":true,
        "unknown_sender_is_explicitly_rejected":true,
        "app_device_acceptance":false}))?,
    )?;
    println!("Multi-device runtime evidence: {}", etcd.root.display());
    Ok(())
}
