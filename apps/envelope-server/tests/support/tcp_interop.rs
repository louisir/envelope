//! Explicit private loopback host. The caller owns its temporary directory,
//! identities and signed HTTP requests. No client secret is accepted here.
use super::*;
use envelope_server::ha::business::{self, MailRecord};
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    io::Write,
};

// The private fixture can synchronize real HTTP requests at the relay.
// Never alter the request or its response. Both timestamps around next.run
// exclude time spent waiting for the other recipients.
pub(super) fn observe_receipts(router: axum::Router, node: &str) -> axum::Router {
    use axum::{extract::Request, middleware::{self, Next}};
    use std::sync::atomic::{AtomicUsize, Ordering};
    if node != "S1" || env::var_os("ENVELOPE_TCP_INTEROP").is_none()
        || env::var("ENVELOPE_NET01_ACCOUNTS").as_deref() != Ok("two")
    {
        return router;
    }
    let count = match env::var("ENVELOPE_NET01_CONCURRENT").as_deref() {
        Ok("2") => 2,
        Ok("3") => 3,
        _ => return router,
    };
    let sync = Arc::new((tokio::sync::Barrier::new(count), AtomicUsize::new(0)));
    let start = std::time::Instant::now();
    router.layer(middleware::from_fn(move |req: Request, next: Next| {
        let sync = sync.clone();
        async move {
            let path = req.uri().path().to_owned();
            if !path.starts_with("/v2/mailbox/") || !path.ends_with("/results") {
                return next.run(req).await;
            }
            let number = sync.1.fetch_add(1, Ordering::Relaxed);
            let arrived = start.elapsed().as_micros();
            let joined = number < count && tokio::time::timeout(
                Duration::from_secs(4), sync.0.wait(),
            ).await.is_ok();
            let begin = start.elapsed().as_micros();
            let response = next.run(req).await;
            let end = start.elapsed().as_micros();
            println!("NET01_RESULT {}", json!({"path":path, "arrived_us":arrived,
                "begin_us":begin, "end_us":end, "joined":joined,
                "status":response.status().as_u16()}));
            response
        }
    }))
}

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Stop {
    ids: Vec<String>,
    #[serde(default)]
    direct: Vec<EnvelopeBinding>,
}

fn save(dir: &Path, name: &str, data: Value) -> Result<()> {
    let pending = dir.join(format!("{name}.partial"));
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&pending)?;
    file.write_all(&serde_json::to_vec(&data)?)?;
    file.sync_all()?;
    drop(file);
    let target = dir.join(name);
    ensure!(!target.try_exists()?, "output already exists");
    fs::rename(pending, target)?;
    Ok(())
}

fn output(path: PathBuf) -> Result<PathBuf> {
    ensure!(
        path.is_absolute() && path.is_dir(),
        "need an isolated absolute directory"
    );
    let path = path.canonicalize()?;
    let base = PathBuf::from(env::var_os("LOCALAPPDATA").context("missing LOCALAPPDATA")?);
    let private = ["Temp", "EnvelopeAcceptance"]
        .iter()
        .filter_map(|leaf| base.join(leaf).canonicalize().ok())
        .any(|allowed| path.starts_with(allowed));
    ensure!(
        private
            && path
                .file_name()
                .and_then(|s| s.to_str())
                .is_some_and(|s| s.starts_with("read-interop-") && s.len() > "read-interop-".len()),
        "unexpected host workspace"
    );
    for name in ["relay.json", "relay-done.json", "stop.json"] {
        ensure!(
            !path.join(name).try_exists()?,
            "previous execution data found"
        );
    }
    Ok(path)
}

async fn audit(
    node: &HttpNode,
    expected: &BTreeSet<String>,
    rejected: &BTreeSet<String>,
    direct: &[EnvelopeBinding],
    config: &ClusterConfigV2,
    observed: &BTreeMap<String, u64>,
) -> Result<BTreeMap<String, Value>> {
    let store = &node.coordinator.store;
    // Reconciliation retains the last signed result even after both durable
    // copies have applied it. Match every guard, including its signed body.
    let mut guards = node.coordinator.control.read_prefix("result_inbox").await?;
    ensure!(
        guards.len() == expected.len() + direct.len(),
        "result guard inventory mismatch"
    );
    let mut inventory = BTreeMap::new();
    let rows = store.objects_by_kind("mailbox", "", 1000).await?;
    let receipts = store.objects_by_kind("recipient_result", "", 1000).await?;
    ensure!(
        rows.len() == expected.len() && receipts.len() == expected.len() + direct.len(),
        "mailbox or receipt inventory mismatch"
    );
    let mut deliveries = Vec::new();
    for row in rows {
        let mail: MailRecord = serde_json::from_slice(&row.value)?;
        let binding = &mail.binding;
        ensure!(
            expected.contains(&binding.envelope_id)
                && row.key == business::mail_key(binding)?
                && row.terminal
                && !mail.expired,
            "unexpected, pending or expired mailbox entry"
        );
        let result = mail.result.context("missing signed result")?;
        deliveries.push((mail.binding, result, json!([row.version, sha256_b64(&row.value)])));
    }
    // A direct recipient can upload its signed result on the next sync
    // without any mailbox payload ever existing. Verify against the sender's
    // original binding, with the same guard and signature checks as mail.
    for binding in direct {
        let key = business::detached_result_key(&business::mail_key(binding)?);
        let row = receipts.iter().find(|r| r.key == key && r.terminal)
            .context("missing uploaded direct result")?;
        let entry: business::ResultRecord = serde_json::from_slice(&row.value)?;
        deliveries.push((binding.clone(), entry.result, Value::Null));
    }
    for (binding, result, stored) in &deliveries {
        let key = business::mail_key(binding)?;
        let required = if rejected.contains(&binding.envelope_id) {
            RecipientOutcome::Rejected
        } else {
            RecipientOutcome::Delivered
        };
        ensure!(
            result.outcome == required && result.received_at.0 < binding.not_after.0,
            "unexpected recipient result or late result"
        );
        let contact = business::contact(store, &binding.recipient_key_id).await?;
        result.verify(&contact, binding)?;
        let guard = guards
            .remove(&format!("result_inbox/{key}"))
            .context("missing result guard")?;
        let fields: Value = serde_json::from_slice(&guard.value)?;
        let body = fields["body_json"]
            .as_str()
            .context("missing guard body")?
            .as_bytes();
        let auth: RequestAuth = serde_json::from_value(fields["auth"].clone())?;
        // This is a historical check of an already accepted request. Use the
        // first server-side observation of these exact bytes, never a timestamp
        // supplied by the client. Unobserved guards still require freshness now.
        let guard_hash = sha256_b64(&guard.value);
        let observed_at = observed.get(&guard_hash).copied().unwrap_or_else(now_ms);
        auth.verify(
            &contact,
            config,
            RequestKind::RecordResult,
            body,
            observed_at,
            300_000,
        )?;
        let proof: RecordResultBody = serde_json::from_slice(body)?;
        ensure!(
            auth.actor_id == binding.recipient_key_id
                && proof.result == *result
                && proof.recipient_contact == contact
                && fields["result"] == json!(result)
                && fields["contact"] == json!(contact),
            "result guard differs from signed mailbox record"
        );
        let receipt_key = business::detached_result_key(&key);
        let receipt = receipts
            .iter()
            .find(|r| r.key == receipt_key && r.terminal)
            .context("missing terminal detached receipt")?;
        let entry: Value = serde_json::from_slice(&receipt.value)?;
        ensure!(
            entry["result"] == json!(result) && entry["recipient_contact"] == json!(contact),
            "detached receipt differs from the signed mailbox record"
        );
        let summary = json!([
            guard_hash,
            stored,
            receipt.version,
            sha256_b64(&receipt.value)
        ]);
        ensure!(
            inventory
                .insert(binding.envelope_id.clone(), summary)
                .is_none(),
            "duplicate envelope"
        );
    }
    ensure!(guards.is_empty(), "unknown result guards");
    Ok(inventory)
}

async fn serve(dir: &Path) -> Result<()> {
    let etcd = EtcdCluster::start()?;
    let admin = Identity::generate("tcp-interoperability-admin");
    let keys = [Identity::generate("S1"), Identity::generate("S2")];
    let now = now_ms();
    let mut config = ClusterConfigV2 {
        protocol_version: 2,
        cluster_id: format!(
            "lab-tcp-{}",
            etcd.root
                .file_name()
                .context("missing test stamp")?
                .to_string_lossy()
        ),
        control_generation: 1.into(),
        config_epoch: 1.into(),
        business_nodes: keys
            .iter()
            .enumerate()
            .map(|(i, key)| {
                let id = format!("S{}", i + 1);
                BusinessNode {
                    node_incarnation: format!("{id}-disk-1"),
                    node_id: id,
                    public_url: format!("https://127.0.0.1:{}/", i + 1),
                    signing_public: key.public.signing_public.clone(),
                }
            })
            .collect(),
        control_node_ids: vec!["Q".into(), "S1".into(), "S2".into()],
        issued_at: (now - 1000).into(),
        not_after: (now + 3_600_000).into(),
        signature: String::new(),
    };
    config.sign(&admin.signing_secret)?;
    config.verify(&admin.public.signing_public, now)?;
    let [s1, s2] = serve_pair(
        &etcd,
        &config,
        &admin,
        [&keys[0], &keys[1]],
        Default::default(),
    )
    .await?;
    let mut tasks = OwnedTasks(vec![s1.coordinator.start()]);
    tokio::time::timeout(Duration::from_secs(30), async {
        loop {
            if let Ok(status) = s1.coordinator.status("interop-host-initial".into()).await
                && status.role == NodeRole::Leader
                && status.ready
                && status.mode == ServiceMode::Normal
            {
                break;
            }
            tokio::time::sleep(Duration::from_millis(75)).await;
        }
    })
    .await
    .context("S1 not ready")?;
    tasks.0.push(s2.coordinator.start());
    ensure!(
        finish_replication(&s1, &s2).await? == 0,
        "nonempty initial head"
    );
    if env::var("ENVELOPE_NET01_ACCOUNTS").as_deref() == Ok("two") {
        acceptance_fixture::tcp_accounts(dir, &s1).await?;
        ensure!(finish_replication(&s1, &s2).await? == 2, "roster replication");
    }
    save(
        dir,
        "relay.json",
        json!({"s1_url":s1.url, "config":config, "admin_public":admin.public.signing_public}),
    )?;
    let stop = dir.join("stop.json");
    let timed = env::var("ENVELOPE_GROUP_LAB").as_deref() == Ok("four")
        && env::var("ENVELOPE_D4_AUDIT").as_deref() == Ok("1");
    let mut observed = BTreeMap::new();
    let mut last_scan = std::time::Instant::now();
    while !stop.try_exists()? {
        if timed && last_scan.elapsed() >= Duration::from_secs(30) {
            let entries = s1.coordinator.control.read_prefix("result_inbox").await?;
            let at = now_ms();
            for entry in entries.values() {
                observed.entry(sha256_b64(&entry.value)).or_insert(at);
            }
            last_scan = std::time::Instant::now();
        }
        tokio::time::sleep(Duration::from_millis(75)).await;
    }
    ensure!(
        fs::symlink_metadata(&stop)?.is_file() && stop.metadata()?.len() <= 131072,
        "unexpected stop file"
    );
    let Stop { ids, direct } = serde_json::from_slice(&fs::read(&stop)?)?;
    let expected: BTreeSet<_> = ids.iter().cloned().collect();
    let direct_ids: BTreeSet<_> = direct.iter().map(|b| b.envelope_id.clone()).collect();
    ensure!(
        (direct.is_empty() || env::var("ENVELOPE_GROUP_LAB").as_deref() == Ok("four"))
            && direct_ids.len() == direct.len() && expected.is_disjoint(&direct_ids)
            && direct.len() + ids.len() < 1000,
        "invalid direct inventory"
    );
    ensure!(
        expected.len() == ids.len() && ids.len() < 1000 && ids.iter().all(|id| !id.is_empty()),
        "invalid planned envelope set"
    );
    let head = finish_replication(&s1, &s2).await?;
    ensure!(
        !ids.is_empty() || !direct.is_empty() || head == 0,
        "zero-send probe requires empty cluster"
    );
    ensure!(
        s1.coordinator
            .control
            .read_prefix("staged")
            .await?
            .is_empty(),
        "pending staged work at close"
    );
    if timed {
        save(&dir, "guard-times.json", json!(observed))?;
    }
    // Explicit four-device unknown-sender case. The first two messages target
    // two devices each. All other tests still require only delivered results.
    let rejected = if env::var("ENVELOPE_UNKNOWN_FIRST_FOUR").as_deref() == Ok("1") {
        ensure!(timed && ids.len() == 22 && direct.is_empty(), "unknown-sender fixture");
        ids.iter().take(4).cloned().collect()
    } else {
        BTreeSet::new()
    };
    let a = audit(&s1, &expected, &rejected, &direct, &config, &observed).await?;
    let b = audit(&s2, &expected, &rejected, &direct, &config, &observed).await?;
    ensure!(
        a == b && head == finish_replication(&s1, &s2).await?,
        "replica state changed"
    );
    drop(tasks);
    drop((s1, s2));
    drop(etcd);
    save(
        dir,
        "relay-done.json",
        json!({"ids":ids, "direct_ids":direct_ids, "head":head, "verified":true, "result_guards_verified":a.len()}),
    )
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
#[ignore = "private TCP interop host, exact invocation only"]
async fn host() -> Result<()> {
    let Some(path) = env::var_os("ENVELOPE_TCP_INTEROP") else {
        return Ok(());
    };
    if !env::args_os().any(|arg| arg == "--exact") {
        return Ok(());
    }
    let dir = output(PathBuf::from(path))?;
    // One isolated group run includes several rounds of membership changes
    // and reopening all four clients before the final replica audit.
    let seconds = match env::var("ENVELOPE_GROUP_LAB").as_deref() {
        // MD-18 keeps the private relay live while one client is out for 30 minutes.
        Ok("four") if env::var("ENVELOPE_D4_BACKLOG").as_deref() == Ok("120") => 2700,
        Ok("four") => 1500,
        _ => 160,
    };
    tokio::time::timeout(Duration::from_secs(seconds), serve(&dir))
        .await
        .context("interop deadline exceeded")?
}
