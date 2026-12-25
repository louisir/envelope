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
    config: &ClusterConfigV2,
) -> Result<BTreeMap<String, Value>> {
    let store = &node.coordinator.store;
    // Reconciliation retains the last signed result even after both durable
    // copies have applied it. Match every guard, including its signed body.
    let mut guards = node.coordinator.control.read_prefix("result_inbox").await?;
    ensure!(
        guards.len() == expected.len(),
        "result guard inventory mismatch"
    );
    let mut inventory = BTreeMap::new();
    let rows = store.objects_by_kind("mailbox", "", 1000).await?;
    let receipts = store.objects_by_kind("recipient_result", "", 1000).await?;
    ensure!(
        rows.len() == expected.len() && receipts.len() == expected.len(),
        "mailbox or receipt inventory mismatch"
    );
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
        let result = mail.result.as_ref().context("missing signed result")?;
        ensure!(
            result.outcome == RecipientOutcome::Delivered
                && result.received_at.0 < binding.not_after.0,
            "not a delivered result before expiry"
        );
        let contact = business::contact(store, &binding.recipient_key_id).await?;
        result.verify(&contact, binding)?;
        let guard = guards
            .remove(&format!("result_inbox/{}", row.key))
            .context("missing result guard")?;
        let fields: Value = serde_json::from_slice(&guard.value)?;
        let body = fields["body_json"]
            .as_str()
            .context("missing guard body")?
            .as_bytes();
        let auth: RequestAuth = serde_json::from_value(fields["auth"].clone())?;
        auth.verify(
            &contact,
            config,
            RequestKind::RecordResult,
            body,
            now_ms(),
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
        let receipt_key = business::detached_result_key(&row.key);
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
            sha256_b64(&guard.value),
            row.version,
            sha256_b64(&row.value),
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
    while !stop.try_exists()? {
        tokio::time::sleep(Duration::from_millis(75)).await;
    }
    ensure!(
        fs::symlink_metadata(&stop)?.is_file() && stop.metadata()?.len() <= 131072,
        "unexpected stop file"
    );
    let Stop { ids } = serde_json::from_slice(&fs::read(&stop)?)?;
    let expected: BTreeSet<_> = ids.iter().cloned().collect();
    ensure!(
        expected.len() == ids.len() && ids.len() < 1000 && ids.iter().all(|id| !id.is_empty()),
        "invalid planned envelope set"
    );
    let head = finish_replication(&s1, &s2).await?;
    ensure!(
        !ids.is_empty() || head == 0,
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
    let a = audit(&s1, &expected, &config).await?;
    let b = audit(&s2, &expected, &config).await?;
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
        json!({"ids":ids, "head":head, "verified":true, "result_guards_verified":a.len()}),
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
    tokio::time::timeout(Duration::from_secs(160), serve(&dir))
        .await
        .context("interop deadline exceeded")?
}
