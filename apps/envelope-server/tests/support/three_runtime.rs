//! Each relay gets its own SQLite database and HTTP listeners. All three
//! use the real control quorum. Simulate the peer ID inserted by an mTLS
//! gateway with client default headers on isolated loopback transports.
use super::*;
use axum::{
    extract::Request,
    middleware::{Next, from_fn},
    response::Response,
};
use std::{
    collections::BTreeMap,
    sync::atomic::{AtomicBool, Ordering},
};

struct Relay {
    node: HttpNode,
    online: Arc<AtomicBool>,
    stalled: Arc<AtomicBool>,
    background: Option<JoinHandle<()>>,
}
impl Relay {
    fn start(&mut self) {
        self.online.store(true, Ordering::Release);
        assert!(self.background.is_none());
        self.background = Some(self.node.coordinator.start());
    }

    async fn disconnect(&mut self) {
        self.online.store(false, Ordering::Release);
        if let Some(task) = self.background.take() {
            task.abort();
            let _ = task.await;
        }
        // Drop stops renewal and attempts lease revocation. Never select
        // a winner with try_acquire or synthesize readiness in this test.
        *self.node.coordinator.session.write().await = None;
    }
}
impl Drop for Relay {
    fn drop(&mut self) {
        if let Some(task) = &self.background {
            task.abort();
        }
    }
}

#[path = "membership_runtime.rs"]
mod membership;

struct Epoch<'a> {
    etcd: &'a EtcdCluster,
    config: &'a ClusterConfigV2,
    admin: &'a Identity,
    archives: &'a [ClusterConfigV2],
}

async fn serve(
    epoch: &Epoch<'_>,
    key: &Identity,
    id: &str,
    internal: tokio::net::TcpListener,
    mut peers: BTreeMap<String, String>,
    existing: Option<V2Store>,
) -> Result<Relay> {
    let (etcd, config, admin) = (epoch.etcd, epoch.config, epoch.admin);
    let control = open_control(&etcd.endpoints, config).await?;
    let public = tokio::net::TcpListener::bind("127.0.0.1:0").await?;
    let url = format!("http://{}", public.local_addr()?);
    let store = match existing {
        Some(store) => store,
        None => {
            V2Store::open(
                &etcd.root.join(format!("{id}.sqlite3")),
                DatabaseIdentity {
                    cluster_id: config.cluster_id.clone(),
                    control_generation: config.control_generation.0,
                    node_id: id.into(),
                    node_incarnation: config.node(id)?.node_incarnation.clone(),
                },
            )
            .await?
        }
    };
    let mut headers = reqwest::header::HeaderMap::new();
    headers.insert("x-envelope-peer", format!("CN=envelope-{id}").parse()?);
    let client = reqwest::Client::builder()
        .no_proxy()
        .timeout(Duration::from_secs(10))
        .default_headers(headers)
        .build()?;
    peers.remove(id);
    let coordinator = Arc::new(
        Coordinator::new_with_peers(
            config.clone(),
            id.into(),
            store,
            control,
            client,
            peers,
            key.signing_secret.clone(),
        )?
        .with_history(&admin.public.signing_public, epoch.archives.to_vec())?,
    );
    let state = ApiState {
        coordinator: coordinator.clone(),
        development_loopback: false,
    };
    let online = Arc::new(AtomicBool::new(true));
    let gate = online.clone();
    let stalled = Arc::new(AtomicBool::new(false));
    let blocked = stalled.clone();
    let available = from_fn(move |request: Request, next: Next| {
        let gate = gate.clone();
        let blocked = blocked.clone();
        async move {
            if blocked.load(Ordering::Acquire) {
                tokio::time::sleep(Duration::from_secs(30)).await;
            }
            if gate.load(Ordering::Acquire) {
                next.run(request).await
            } else {
                Response::builder()
                    .status(503)
                    .body(axum::body::Body::empty())
                    .unwrap()
            }
        }
    });
    let public_app = public_router(state.clone()).layer(available.clone());
    let internal_app = internal_router(state).layer(available);
    let tasks = vec![
        tokio::spawn(async move { axum::serve(public, public_app).await.unwrap() }),
        tokio::spawn(async move { axum::serve(internal, internal_app).await.unwrap() }),
    ];
    Ok(Relay {
        node: HttpNode {
            coordinator,
            url,
            tasks,
        },
        online,
        stalled,
        background: None,
    })
}

async fn elect(candidates: &[&Relay], old_term: u64) -> Result<(usize, u64)> {
    let start = tokio::time::Instant::now();
    loop {
        for (index, relay) in candidates.iter().enumerate() {
            let status = relay
                .node
                .coordinator
                .status("three-replica-challenge".into())
                .await?;
            if status.role == NodeRole::Leader
                && status.ready
                && status.mode == ServiceMode::Normal
                && status.leader_term.0 > old_term
            {
                println!(
                    "Leader {} elected, term {}, elapsed {} ms",
                    status.node_id,
                    status.leader_term.0,
                    start.elapsed().as_millis()
                );
                return Ok((index, status.leader_term.0));
            }
        }
        ensure!(
            start.elapsed() < Duration::from_secs(45),
            "election did not reach normal mode"
        );
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
#[ignore = "requires ETCD_BIN; runs three private etcd processes and three HTTP/SQLite relays"]
async fn three_relays_recover_and_take_over() -> Result<()> {
    let etcd = EtcdCluster::start()?;
    let admin = Identity::generate("administrator");
    let ids = ["S1", "S2", "S3"];
    let keys = ids.map(Identity::generate);
    let mut config = ClusterConfigV2 {
        protocol_version: 2,
        cluster_id: format!("three-{}", etcd.root.file_name().unwrap().to_string_lossy()),
        control_generation: 1.into(),
        config_epoch: 3.into(),
        business_nodes: ids
            .iter()
            .zip(&keys)
            .map(|(id, key)| BusinessNode {
                node_id: (*id).into(),
                public_url: format!("https://{}.example.test/", id.to_ascii_lowercase()),
                signing_public: key.public.signing_public.clone(),
                node_incarnation: format!("{id}-disk-1"),
            })
            .collect(),
        control_node_ids: vec!["Q".into(), "S1".into(), "S2".into()],
        issued_at: (now_ms() - 1000).into(),
        not_after: (now_ms() + 3_600_000).into(),
        signature: String::new(),
    };
    config.sign(&admin.signing_secret)?;
    let bind = || tokio::net::TcpListener::bind("127.0.0.1:0");
    let sockets = [bind().await?, bind().await?, bind().await?];
    let peers: BTreeMap<_, _> = ids
        .iter()
        .zip(&sockets)
        .map(|(id, socket)| {
            (
                id.to_string(),
                format!("http://{}", socket.local_addr().unwrap()),
            )
        })
        .collect();
    let [a, b, c] = sockets;
    let epoch = Epoch {
        etcd: &etcd,
        config: &config,
        admin: &admin,
        archives: &[],
    };
    let mut s1 = serve(&epoch, &keys[0], "S1", a, peers.clone(), None).await?;
    let mut s2 = serve(&epoch, &keys[1], "S2", b, peers.clone(), None).await?;
    let mut s3 = serve(&epoch, &keys[2], "S3", c, peers.clone(), None).await?;
    let http = reqwest::Client::builder()
        .no_proxy()
        .timeout(Duration::from_secs(15))
        .build()?;
    let alice = Identity::generate("Alice");
    let bob = Identity::generate("Bob");
    let write = async |leader: &Relay, counter, pair: [&str; 2]| {
        let (request, binding, bytes) = store_request(&config, &alice, &bob, counter)?;
        let receipt: CommitReceipt =
            serde_json::from_value(post(&http, &leader.node, "envelopes", &request).await?)?;
        receipt.verify_with_history(&config, &admin.public.signing_public, &binding)?;
        ensure!(
            receipt.storage_state == StorageState::Replicated,
            "two copies required"
        );
        ensure!(
            receipt
                .replica_evidence
                .iter()
                .map(|ack| ack.node_id.as_str())
                .eq(pair),
            "storage evidence did not match surviving pair"
        );
        Ok::<_, anyhow::Error>((request, binding, bytes, receipt))
    };

    // Delay background loops to exercise each member's election eligibility
    // deterministically. A responder can still service prepares and payloads.
    s3.disconnect().await;
    s1.start();
    let (_, t1) = elect(&[&s1], 0).await?;
    register(&http, &s1.node, &config, &alice).await?;
    register(&http, &s1.node, &config, &bob).await?;
    let (request1, binding, ciphertext, original) = write(&s1, 1, ["S1", "S2"]).await?;
    ensure!(
        s3.node.coordinator.store.applied_index().await? == 0,
        "isolated S3 mutated"
    );
    let op = s1
        .node
        .coordinator
        .store
        .prepared_operation(&original.replica_evidence[0].attempt_id)
        .await?
        .context("missing prepared payload")?;
    let wrong_source = http
        .post(format!("{}/internal/v2/prepare", peers["S2"]))
        .header("x-envelope-peer", "CN=envelope-S3")
        .json(&op)
        .send()
        .await?;
    ensure!(
        wrong_source.json::<Value>().await?["code"] == "AUTH_FAILED",
        "non-leader prepare accepted"
    );

    // Isolate S1 from both business peers while control quorum is intact.
    // Only S1 has the resulting single-copy body.
    s2.disconnect().await;
    let deadline = tokio::time::Instant::now() + Duration::from_secs(20);
    loop {
        let status = s1
            .node
            .coordinator
            .status("degraded-challenge".into())
            .await?;
        if status.ready && status.mode == ServiceMode::Degraded {
            break;
        }
        ensure!(
            tokio::time::Instant::now() < deadline,
            "no degraded readiness"
        );
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    let (single, single_binding, single_bytes) = store_request(&config, &alice, &bob, 5)?;
    let staged: CommitReceipt =
        serde_json::from_value(post(&http, &s1.node, "envelopes", &single).await?)?;
    staged.verify_with_history(&config, &admin.public.signing_public, &single_binding)?;
    ensure!(staged.storage_state == StorageState::StagedSingle && staged.commit_index.is_none());

    // S3 has no prepares and S1 is unreachable. It must recover exclusively
    // from S2, then re-attest the unchanged S1/S2 proof after becoming leader.
    s1.disconnect().await;
    s2.online.store(true, Ordering::Release);
    s3.start();
    let (_, t3) = elect(&[&s3], t1).await?;
    let pull = request(
        &config,
        &bob,
        RequestKind::PullMailbox,
        "recover-three",
        json!({"limit":50,"cursor":null}),
    )?;
    let inbox: PullMailboxResponseV2 = serde_json::from_value(
        post(
            &http,
            &s3.node,
            &format!("mailbox/{}/pull", bob.public.key_id),
            &pull,
        )
        .await?,
    )?;
    ensure!(
        inbox.items.len() == 1 && inbox.items[0].binding == binding,
        "committed item lost"
    );
    ensure!(
        inbox.next_cursor.is_none(),
        "missing body must not pin a cursor"
    );
    let query = request(
        &config,
        &alice,
        RequestKind::DeliveryStatus,
        "status-after-leader-loss",
        json!({"bindings":[single_binding]}),
    )?;
    let statuses: DeliveryStatusResponseV2 =
        serde_json::from_value(post(&http, &s3.node, "delivery/status", &query).await?)?;
    let pending = statuses.items[0]
        .receipt
        .as_ref()
        .context("lost single-copy guard")?;
    pending.verify_with_history(&config, &admin.public.signing_public, &single_binding)?;
    ensure!(
        pending.node_id == "S3"
            && pending.storage_state == StorageState::StagedSingle
            && pending.commit_index.is_none()
            && pending.staged_guard_revision == staged.staged_guard_revision
            && pending.replica_evidence == staged.replica_evidence,
        "altered single-copy evidence"
    );
    ensure!(
        s3.node.coordinator.control.snapshot(&[]).await?.head_index == 3,
        "a missing single copy advanced the commit watermark"
    );
    let item = &inbox.items[0];
    item.receipt
        .verify_with_history(&config, &admin.public.signing_public, &binding)?;
    ensure!(
        item.receipt.node_id == "S3" && item.receipt.replica_evidence == original.replica_evidence,
        "new leader changed the original proof"
    );
    ensure!(
        item.envelope_b64 == encode_bytes(&ciphertext)
            && decrypt_opaque_text(&bob, &alice.public, &ciphertext)? == "durable runtime payload",
        "recovered payload changed"
    );
    let retry: CommitReceipt =
        serde_json::from_value(post(&http, &s3.node, "envelopes", &request1).await?)?;
    ensure!(
        retry.commit_index == original.commit_index,
        "duplicate commit after takeover"
    );
    write(&s3, 2, ["S2", "S3"]).await?;

    // Restore the owner without a client resend. Background reconciliation
    // must fetch the unavailable body and obtain a real second signature.
    s1.online.store(true, Ordering::Release);
    let deadline = tokio::time::Instant::now() + Duration::from_secs(20);
    while s3.node.coordinator.store.applied_index().await? < 5 {
        ensure!(
            tokio::time::Instant::now() < deadline,
            "single-copy reconciliation stalled"
        );
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    let resumed = request(
        &config,
        &bob,
        RequestKind::PullMailbox,
        "pull-after-owner-return",
        json!({"limit":50,"cursor":inbox.next_cursor}),
    )?;
    let recovered: PullMailboxResponseV2 = serde_json::from_value(
        post(
            &http,
            &s3.node,
            &format!("mailbox/{}/pull", bob.public.key_id),
            &resumed,
        )
        .await?,
    )?;
    let recovered_body = recovered
        .items
        .iter()
        .find(|item| item.binding == single_binding)
        .context("recovered single copy missing from next pull")?;
    recovered_body.receipt.verify_with_history(
        &config,
        &admin.public.signing_public,
        &single_binding,
    )?;
    ensure!(
        recovered_body.envelope_b64 == encode_bytes(&single_bytes)
            && recovered_body.receipt.storage_state == StorageState::Replicated
            && recovered_body.receipt.replica_evidence.len() == 2,
        "recovered body differs"
    );
    println!(
        "Staged proof preserved through owner loss; signed replication and pull resumed on owner return"
    );

    // S2 must now make the same transition with S3 absent.
    s3.disconnect().await;
    s1.online.store(true, Ordering::Release);
    s2.start();
    let (_, t2) = elect(&[&s2], t3).await?;
    write(&s2, 3, ["S1", "S2"]).await?;

    // Start both contenders before the next outage, then let them race.
    s1.start();
    s3.start();
    for relay in [&s1, &s3] {
        relay.node.coordinator.catch_up(6).await?;
    }
    s2.disconnect().await;
    let contenders = [&s1, &s3];
    let (winner, _) = elect(&contenders, t2).await?;
    write(contenders[winner], 4, ["S1", "S3"]).await?;
    s2.start();
    let head = s2.node.coordinator.control.snapshot(&[]).await?.head_index;
    ensure!(
        head == 7,
        "expected two registrations and five independent writes"
    );
    for relay in [&s1, &s2, &s3] {
        relay.node.coordinator.catch_up(head).await?;
        ensure!(
            relay.node.coordinator.store.applied_index().await? == head,
            "replica did not catch up"
        );
    }
    println!(
        "All three replicas applied {head} committed decisions at {}",
        etcd.root.display()
    );
    Ok(())
}
