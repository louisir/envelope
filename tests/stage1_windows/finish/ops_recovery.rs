// Included only in the generated private ha_runtime test. No external endpoint.
async fn rehearse(
    dir: &Path,
    etcd: &EtcdCluster,
    admin: &Identity,
    keys: &[Identity; 2],
    old: &ClusterConfigV2,
    mut nodes: [HttpNode; 2],
    mut tasks: OwnedTasks,
) -> Result<(ClusterConfigV2, [HttpNode; 2], OwnedTasks)> {
    use envelope_server::ha::recovery;
    use etcd_client::{Compare, CompareOp, Txn, TxnOp};
    ensure!(etcd.endpoints.len() == 3 && etcd.endpoints.iter().all(|s| s.starts_with("http://127.0.0.1:")));
    let signal = dir.join("recover-now");
    while !signal.try_exists()? {
        ensure!(!dir.join("stop.json").try_exists()?, "driver stopped before rehearsal");
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    let head = finish_replication(&nodes[0], &nodes[1]).await?;
    ensure!(head > 0 && old.config_epoch.0 == 1);
    let control = nodes[0].coordinator.control.clone();
    let start = now_ms();
    let mut hashes = Vec::new();
    for (n, node) in nodes.iter().enumerate() {
        let manifest = recovery::backup(
            node.coordinator.store.path(), &dir.join(format!("backup-{n}")),
            old.clone(), vec![], &admin.public.signing_public, &keys[n].signing_secret, now_ms()
        ).await?;
        hashes.push(manifest.database_sha256);
    }
    ensure!(finish_replication(&nodes[0], &nodes[1]).await? == head);
    let loss = now_ms();
    for task in tasks.0.drain(..) {
        task.abort();
        let _ = task.await;
    }
    for node in &mut nodes {
        for task in node.tasks.drain(..) {
            task.abort();
            let _ = task.await;
        }
    }
    drop(nodes);
    let limit = tokio::time::Instant::now() + Duration::from_secs(30);
    loop {
        let status = control.snapshot(&[]).await?;
        ensure!(status.head_index == head);
        if status.leader.is_none() && status.ready.is_none() { break; }
        ensure!(tokio::time::Instant::now() < limit, "previous lease");
        tokio::time::sleep(Duration::from_millis(80)).await;
    }
    let mut next = old.clone();
    next.config_epoch = 2.into();
    for node in &mut next.business_nodes {
        node.node_incarnation = format!("{}-disk-2", node.node_id);
    }
    next.sign(&admin.signing_secret)?;
    next.verify(&admin.public.signing_public, now_ms())?;
    for (n, node) in next.business_nodes.iter().enumerate() {
        let dest = etcd.root.join(format!("{}.sqlite3",node.node_id));
        ensure!(!dest.exists() && etcd.root.join(format!("{}.before",node.node_id)).is_file());
        let restored = recovery::restore(&dir.join(format!("backup-{n}")), &dest,
            &next, &node.node_id, &admin.public.signing_public, now_ms()).await?;
        ensure!(restored.applied_index == head && restored.source_database_sha256 == hashes[n]);
    }
    let restored = now_ms();
    // Same fenced config update as the membership runtime fixture.
    let mut client = etcd_client::Client::connect(&etcd.endpoints, None).await?;
    let key = |suffix: &str| format!("{}{suffix}", control.prefix());
    let txn = Txn::new().when(vec![
        Compare::value(key("config"), CompareOp::Equal, serde_json::to_vec(old)?),
        Compare::value(key("head"), CompareOp::Equal, head.to_string().into_bytes()),
        Compare::version(key("leader"), CompareOp::Equal, 0),
        Compare::version(key("ready"), CompareOp::Equal, 0),
    ]).and_then(vec![TxnOp::put(key("config"), serde_json::to_vec(&next)?, None)]);
    ensure!(client.txn(txn).await?.succeeded() && control.snapshot(&[]).await.is_err());
    let pair = dr_pair(etcd, &next, admin, [&keys[0], &keys[1]], Default::default(), vec![old.clone()]).await?;
    tasks.0.push(pair[0].coordinator.start());
    tokio::time::timeout(Duration::from_secs(35), async {
        loop {
            if let Ok(status) = pair[0].coordinator.status("interop-dr-check".into()).await
                && status.role == NodeRole::Leader && status.ready && status.mode == ServiceMode::Normal {
                break;
            }
            tokio::time::sleep(Duration::from_millis(75)).await;
        }
    }).await.context("restored pair not ready")?;
    tasks.0.push(pair[1].coordinator.start());
    ensure!(finish_replication(&pair[0], &pair[1]).await? == head);
    save(dir, "recovered.json", json!({
        "s1_url":pair[0].url,"config":next,"head":head,"backup_start":start,"loss":loss,
        "restored":restored,"ready":now_ms(),"snapshots":hashes,"old_config_retired":true
    }))?;
    Ok((next, pair, tasks))
}
