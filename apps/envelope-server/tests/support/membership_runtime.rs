//! Exercise administrator-authorized membership changes against disposable
//! control data and independent business stores. No external endpoints.
use super::*;
use envelope_server::ha::recovery;
use etcd_client::{Compare, CompareOp, Txn, TxnOp};

type Relays = BTreeMap<String, Relay>;
type Stores = BTreeMap<String, V2Store>;
type Identities = BTreeMap<String, Identity>;

fn signed_config(
    etcd: &EtcdCluster,
    admin: &Identity,
    keys: &Identities,
    epoch: u64,
    ids: &[&str],
) -> Result<ClusterConfigV2> {
    let mut config = ClusterConfigV2 {
        protocol_version: 2,
        cluster_id: format!(
            "roster-{}",
            etcd.root.file_name().unwrap().to_string_lossy()
        ),
        control_generation: 1.into(),
        config_epoch: epoch.into(),
        business_nodes: ids
            .iter()
            .map(|id| BusinessNode {
                node_id: id.to_string(),
                public_url: format!("https://{}.example.test/", id.to_ascii_lowercase()),
                signing_public: keys[*id].public.signing_public.clone(),
                node_incarnation: format!("{id}-disk-1"),
            })
            .collect(),
        // S1 can remain a voter after its application role has been removed.
        control_node_ids: vec!["Q".into(), "S1".into(), "S2".into()],
        issued_at: (now_ms() - 1_000).into(),
        not_after: (now_ms() + 3_600_000).into(),
        signature: String::new(),
    };
    config.sign(&admin.signing_secret)?;
    config.verify(&admin.public.signing_public, now_ms())?;
    Ok(config)
}

async fn launch(
    epoch: &Epoch<'_>,
    keys: &Identities,
    mut stores: Stores,
) -> Result<(Relays, BTreeMap<String, String>)> {
    let mut sockets = BTreeMap::new();
    let mut peers = BTreeMap::new();
    for member in &epoch.config.business_nodes {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await?;
        peers.insert(
            member.node_id.clone(),
            format!("http://{}", listener.local_addr()?),
        );
        sockets.insert(member.node_id.clone(), listener);
    }
    let mut nodes = Relays::new();
    for (id, listener) in sockets {
        let relay = serve(
            epoch,
            &keys[&id],
            &id,
            listener,
            peers.clone(),
            stores.remove(&id),
        )
        .await?;
        nodes.insert(id, relay);
    }
    Ok((nodes, peers))
}

async fn transition(
    epoch: &Epoch<'_>,
    mut nodes: Relays,
    next: &ClusterConfigV2,
    head: u64,
) -> Result<Stores> {
    let control = nodes
        .values()
        .next()
        .unwrap()
        .node
        .coordinator
        .control
        .clone();
    let mut stores = Stores::new();
    for (id, relay) in &mut nodes {
        relay.disconnect().await;
        for task in relay.node.tasks.drain(..) {
            task.abort();
            let _ = task.await;
        }
        stores.insert(id.clone(), relay.node.coordinator.store.clone());
    }
    drop(nodes);
    let deadline = tokio::time::Instant::now() + Duration::from_secs(10);
    loop {
        let snapshot = control.snapshot(&[]).await?;
        if snapshot.leader.is_none() && snapshot.ready.is_none() {
            break;
        }
        ensure!(
            tokio::time::Instant::now() < deadline,
            "old lease still present"
        );
        tokio::time::sleep(Duration::from_millis(40)).await;
    }
    next.verify(&epoch.admin.public.signing_public, now_ms())?;
    ensure!(
        next.cluster_id == epoch.config.cluster_id
            && next.control_generation == epoch.config.control_generation
    );
    ensure!(next.config_epoch > epoch.config.config_epoch);
    // Use only the fresh, fixture-owned endpoints. Swap exactly one signed
    // config with a fenced transaction; preserve every decision and guard.
    let mut client = etcd_client::Client::connect(&epoch.etcd.endpoints, None).await?;
    let key = |suffix: &str| format!("{}{suffix}", control.prefix());
    let transaction = Txn::new()
        .when(vec![
            Compare::value(
                key("config"),
                CompareOp::Equal,
                serde_json::to_vec(epoch.config)?,
            ),
            Compare::value(key("head"), CompareOp::Equal, head.to_string().into_bytes()),
            Compare::version(key("leader"), CompareOp::Equal, 0),
            Compare::version(key("ready"), CompareOp::Equal, 0),
        ])
        .and_then(vec![TxnOp::put(
            key("config"),
            serde_json::to_vec(next)?,
            None,
        )]);
    ensure!(
        client.txn(transaction).await?.succeeded(),
        "membership transition was not fenced"
    );
    ensure!(
        control.snapshot(&[]).await.is_err(),
        "obsolete control config retained authority"
    );
    let old = &epoch.config.business_nodes[0];
    ensure!(
        control
            .try_acquire(&old.node_id, &old.node_incarnation, "obsolete-session-0000")
            .await
            .is_err(),
        "old configuration elected a leader"
    );
    Ok(stores)
}

fn isolate_except(nodes: &Relays, active: &[&str]) {
    for (id, relay) in nodes {
        relay
            .online
            .store(active.contains(&id.as_str()), Ordering::Release);
    }
}

fn verify_pair(receipt: &CommitReceipt, pair: [&str; 2]) -> Result<()> {
    ensure!(receipt.storage_state == StorageState::Replicated && receipt.commit_index.is_some());
    ensure!(
        receipt
            .replica_evidence
            .iter()
            .map(|a| a.node_id.as_str())
            .eq(pair),
        "decision does not carry the actual surviving pair"
    );
    Ok(())
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
#[ignore = "requires ETCD_BIN; isolated membership 5 -> 6 -> 4 -> 2 with signed history"]
async fn signed_membership_add_remove_replay() -> Result<()> {
    let etcd = EtcdCluster::start()?;
    let admin = Identity::generate("roster-admin");
    let keys: Identities = ["S1", "S2", "S3", "S4", "S5", "S6"]
        .into_iter()
        .map(|id| (id.into(), Identity::generate(id)))
        .collect();
    let alice = Identity::generate("Alice");
    let bob = Identity::generate("Bob");
    let http = reqwest::Client::builder()
        .no_proxy()
        .timeout(Duration::from_secs(15))
        .build()?;
    let first = signed_config(&etcd, &admin, &keys, 1, &["S1", "S2", "S3", "S4", "S5"])?;
    let added = signed_config(
        &etcd,
        &admin,
        &keys,
        2,
        &["S1", "S2", "S3", "S4", "S5", "S6"],
    )?;
    let pruned = signed_config(&etcd, &admin, &keys, 3, &["S2", "S3", "S4", "S6"])?;
    let dual = signed_config(&etcd, &admin, &keys, 4, &["S2", "S3"])?;
    let epoch_a = Epoch {
        etcd: &etcd,
        config: &first,
        admin: &admin,
        archives: &[],
    };
    let epoch_b = Epoch {
        etcd: &etcd,
        config: &added,
        admin: &admin,
        archives: std::slice::from_ref(&first),
    };
    let epoch_c = Epoch {
        etcd: &etcd,
        config: &pruned,
        admin: &admin,
        archives: &[first.clone(), added.clone()],
    };
    let epoch_d = Epoch {
        etcd: &etcd,
        config: &dual,
        admin: &admin,
        archives: &[first.clone(), added.clone(), pruned.clone()],
    };
    let write = async |leader: &Relay, config: &ClusterConfigV2, counter, pair: [&str; 2]| {
        let (req, binding, bytes) = store_request(config, &alice, &bob, counter)?;
        let proof: CommitReceipt =
            serde_json::from_value(post(&http, &leader.node, "envelopes", &req).await?)?;
        proof.verify_with_history(config, &admin.public.signing_public, &binding)?;
        verify_pair(&proof, pair)?;
        Ok::<_, anyhow::Error>((binding, proof, bytes))
    };
    let pull = async |leader: &Relay,
                      config: &ClusterConfigV2,
                      expected: &[(EnvelopeBinding, CommitReceipt, Vec<u8>)]| {
        let req = request(
            config,
            &bob,
            RequestKind::PullMailbox,
            &format!("read-{}", config.config_epoch.0),
            json!({"limit":50,"cursor":null}),
        )?;
        let inbox: PullMailboxResponseV2 = serde_json::from_value(
            post(
                &http,
                &leader.node,
                &format!("mailbox/{}/pull", bob.public.key_id),
                &req,
            )
            .await?,
        )?;
        ensure!(
            inbox.items.len() == expected.len(),
            "mailbox changed across membership change"
        );
        for (binding, original, ciphertext) in expected {
            let item = inbox
                .items
                .iter()
                .find(|m| &m.binding == binding)
                .context("lost mailbox item")?;
            item.receipt
                .verify_with_history(config, &admin.public.signing_public, binding)?;
            ensure!(
                item.receipt.replica_evidence == original.replica_evidence
                    && item.receipt.commit_index == original.commit_index
            );
            ensure!(item.receipt.node_id == leader.node.coordinator.node_id);
            ensure!(
                item.envelope_b64 == encode_bytes(ciphertext)
                    && decrypt_opaque_text(&bob, &alice.public, ciphertext)?
                        == "durable runtime payload"
            );
        }
        Ok::<_, anyhow::Error>(())
    };

    let (mut a, _) = launch(&epoch_a, &keys, Stores::new()).await?;
    for id in ["S2", "S3", "S4"] {
        a[id].stalled.store(true, Ordering::Release);
    }
    a.get_mut("S1").unwrap().start();
    let (_, t1) = elect(&[&a["S1"]], 0).await?;
    register(&http, &a["S1"].node, &first, &alice).await?;
    register(&http, &a["S1"].node, &first, &bob).await?;
    let mut mail = vec![write(&a["S1"], &first, 1, ["S1", "S5"]).await?];
    println!("Five members: S5 met the write quorum behind three stalled routes");
    for id in ["S2", "S3", "S4"] {
        a[id].stalled.store(false, Ordering::Release);
    }
    for relay in a.values() {
        relay.node.coordinator.catch_up(3).await?;
    }
    let snapshot = etcd.root.join("pre-expansion");
    recovery::backup(
        a["S4"].node.coordinator.store.path(),
        &snapshot,
        first.clone(),
        vec![],
        &admin.public.signing_public,
        &keys["S4"].signing_secret,
        now_ms(),
    )
    .await?;
    let stores = transition(&epoch_a, a, &added, 3).await?;
    let recovery = recovery::restore(
        &snapshot,
        &etcd.root.join("S6.sqlite3"),
        &added,
        "S6",
        &admin.public.signing_public,
        now_ms(),
    )
    .await?;
    ensure!(recovery.applied_index == 3);

    let (mut b, _) = launch(&epoch_b, &keys, stores).await?;
    isolate_except(&b, &["S4", "S6"]);
    b.get_mut("S6").unwrap().start();
    let (_, t2) = elect(&[&b["S6"]], t1).await?;
    pull(&b["S6"], &added, &mail).await?;
    mail.push(write(&b["S6"], &added, 2, ["S4", "S6"]).await?);
    b["S3"].node.coordinator.catch_up(4).await?;
    b["S4"].node.coordinator.catch_up(4).await?;
    ensure!(b["S2"].node.coordinator.store.applied_index().await? == 3);
    println!("Six members: restored S6 elected and reissued the original S1/S5 receipt");
    let stores = transition(&epoch_b, b, &pruned, 4).await?;

    let (mut c, peers) = launch(&epoch_c, &keys, stores).await?;
    // Remove both original signers. S2 needs decision 4 but neither proof
    // holder is reachable. S3's verified read-repair copy must suffice.
    isolate_except(&c, &["S2", "S3"]);
    c.get_mut("S2").unwrap().start();
    let (_, t3) = elect(&[&c["S2"]], t2).await?;
    pull(&c["S2"], &pruned, &mail).await?;
    let control = &c["S2"].node.coordinator.control;
    ensure!(
        control
            .try_acquire("S1", "S1-disk-1", "removed-session-0000")
            .await
            .is_err()
    );
    let rejected = http
        .get(format!("{}/internal/v2/health", peers["S2"]))
        .header("x-envelope-peer", "CN=envelope-S1")
        .send()
        .await?;
    ensure!(
        rejected.status() == reqwest::StatusCode::FORBIDDEN,
        "removed peer accepted"
    );
    let announced: ClusterConfigV2 = http
        .get(format!("{}/v2/cluster/config", c["S2"].node.url))
        .send()
        .await?
        .json()
        .await?;
    ensure!(announced == pruned, "removed member still advertised");
    mail.push(write(&c["S2"], &pruned, 3, ["S2", "S3"]).await?);
    c["S3"].node.coordinator.catch_up(5).await?;
    println!("Four members: removed S1/S5 fenced, S2 caught up from a non-signer");
    let stores = transition(&epoch_c, c, &dual, 5).await?;

    let (mut d, _) = launch(&epoch_d, &keys, stores).await?;
    d.get_mut("S3").unwrap().start();
    elect(&[&d["S3"]], t3).await?;
    pull(&d["S3"], &dual, &mail).await?;
    write(&d["S3"], &dual, 4, ["S2", "S3"]).await?;
    for relay in d.values() {
        relay.node.coordinator.catch_up(6).await?;
        ensure!(relay.node.coordinator.store.applied_index().await? == 6);
    }
    println!(
        "Two members: all prior receipts verified, both stores at head 6; {}",
        etcd.root.display()
    );
    Ok(())
}
