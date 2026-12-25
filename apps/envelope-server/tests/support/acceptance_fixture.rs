//! Explicit, short-lived test lab. The owner pre-creates an ACL-restricted
//! parent, provides HTTPS loopback proxies, and requests shutdown with "stop".
//! Only public HTTP routers are proxied. All listeners bind 127.0.0.1.
use super::*;
use envelope_core::multidevice::{self, DeviceCertificate, DeviceRoster};
use std::{env, fs, io::Write};

fn output_directory() -> Result<PathBuf> {
    let base = PathBuf::from(env::var_os("LOCALAPPDATA").context("LOCALAPPDATA missing")?)
        .join("EnvelopeAcceptance")
        .canonicalize()?;
    let path = PathBuf::from(env::var_os("ENVELOPE_FIXTURE_DIR").context("fixture dir missing")?);
    ensure!(path.is_absolute(), "absolute fixture directory required");
    let parent = path
        .parent()
        .context("fixture parent missing")?
        .canonicalize()?;
    ensure!(
        parent.starts_with(&base) && parent != base,
        "use a private acceptance run directory"
    );
    let name = path.file_name().context("fixture directory missing")?;
    let path = parent.join(name);
    fs::create_dir(&path)?;
    Ok(path)
}

fn save(dir: &Path, name: &str, value: &Value) -> Result<()> {
    let pending = dir.join(format!("{name}.partial"));
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&pending)?;
    file.write_all(&serde_json::to_vec_pretty(value)?)?;
    file.sync_all()?;
    drop(file);
    fs::rename(pending, dir.join(name))?;
    Ok(())
}

struct Account {
    roster: DeviceRoster,
    devices: [(Identity, DeviceCertificate); 2],
}

async fn account(name: &str, http: &reqwest::Client, node: &HttpNode) -> Result<Account> {
    let root = Identity::generate(name);
    let now = now_ms();
    let devices = [
        multi_device::device(&root, &format!("{name}-A"), now)?,
        multi_device::device(&root, &format!("{name}-W"), now)?,
    ];
    let roster = multidevice::create_roster(
        &root,
        1,
        devices.iter().map(|(_, cert)| cert.clone()).collect(),
        vec![],
        now,
        now + 86_400_000,
    )?;
    let result =
        multi_device::publish(http, node, &node.coordinator.config, &root, &roster, 0).await?;
    ensure!(
        result["status"] == "replicated" && result["object_version"] == "1",
        "fixture roster not replicated"
    );
    // No root private credentials are serialized or retained by Account.
    Ok(Account { roster, devices })
}

// Private NET-01 controller consumes these once over ADB/SSH. Keep them
// outside the evidence tree, never serialize either root identity.
pub(super) async fn tcp_accounts(directory: &Path, node: &HttpNode) -> Result<()> {
    let http = reqwest::Client::builder().no_proxy().timeout(Duration::from_secs(12)).build()?;
    let u = account("U", &http, node).await?;
    let v = account("V", &http, node).await?;
    for (own, peer) in [(&u, &v), (&v, &u)] {
        for (identity, cert) in &own.devices {
            save(directory, &format!("{}.json", cert.device_id), &json!({
                "device_identity":identity, "certificate":cert,
                "root_contact":own.roster.root_contact, "roster":own.roster,
                "peer_contact":peer.roster.root_contact, "peer_roster":peer.roster
            }))?;
        }
    }
    Ok(())
}

fn origin(key: &str) -> Result<String> {
    let value = env::var(key)?;
    let url = reqwest::Url::parse(&value)?;
    ensure!(
        url.scheme() == "https"
            && url.host_str() == Some("127.0.0.1")
            && url.path() == "/"
            && url.username().is_empty()
            && url.password().is_none()
            && url.query().is_none()
            && url.fragment().is_none(),
        "expected HTTPS loopback origin"
    );
    Ok(url.to_string())
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
#[ignore = "explicit --exact invocation with ENVELOPE_FIXTURE_DIR only"]
async fn serve() -> Result<()> {
    if env::var_os("ENVELOPE_FIXTURE_DIR").is_none() || !env::args_os().any(|s| s == "--exact") {
        return Ok(());
    }
    let urls = [
        origin("ENVELOPE_FIXTURE_S1_URL")?,
        origin("ENVELOPE_FIXTURE_S2_URL")?,
    ];
    let admin = Identity::generate("Acceptance admin");
    let keys = [Identity::generate("S1"), Identity::generate("S2")];
    let now = now_ms();
    let mut config = ClusterConfigV2 {
        protocol_version: 2,
        cluster_id: format!("lab-{now}-{}", std::process::id()),
        control_generation: 1.into(),
        config_epoch: 1.into(),
        business_nodes: (0..2)
            .map(|i| {
                let node_id = format!("S{}", i + 1);
                BusinessNode {
                    node_incarnation: format!("{node_id}-disk-1"),
                    node_id,
                    public_url: urls[i].clone(),
                    signing_public: keys[i].public.signing_public.clone(),
                }
            })
            .collect(),
        control_node_ids: vec!["Q".into(), "S1".into(), "S2".into()],
        issued_at: (now - 1000).into(),
        not_after: (now + 86_400_000).into(),
        signature: String::new(),
    };
    config.sign(&admin.signing_secret)?;
    config.verify(&admin.public.signing_public, now)?;
    let output = output_directory()?;
    let etcd = EtcdCluster::start()?;
    let [s1, s2] = serve_pair(
        &etcd,
        &config,
        &admin,
        [&keys[0], &keys[1]],
        Default::default(),
    )
    .await?;
    let mut tasks = OwnedTasks(vec![s1.coordinator.start()]);
    let deadline = tokio::time::Instant::now() + Duration::from_secs(30);
    loop {
        if let Ok(status) = s1
            .coordinator
            .status("acceptance-fixture-start".into())
            .await
            && status.role == NodeRole::Leader
            && status.ready
            && status.mode == ServiceMode::Normal
        {
            break;
        }
        ensure!(tokio::time::Instant::now() < deadline, "leader not ready");
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    tasks.0.push(s2.coordinator.start());
    let http = reqwest::Client::builder()
        .no_proxy()
        .timeout(Duration::from_secs(15))
        .build()?;
    let u = account("U", &http, &s1).await?;
    let v = account("V", &http, &s1).await?;
    let head = finish_replication(&s1, &s2).await?;
    ensure!(head == 2, "unexpected initial commit count");
    let bootstrap = json!({
        "cluster_id":config.cluster_id, "bootstrap_urls":urls, "admin_public":admin.public.signing_public
    });
    for (own, peer) in [(&u, &v), (&v, &u)] {
        for (identity, cert) in &own.devices {
            let lookup = request(
                &config,
                identity,
                RequestKind::LookupDeviceRoster,
                &format!("fixture-lookup-{}", cert.device_id),
                json!({"owner_key_id":peer.roster.root_contact.key_id}),
            )?;
            let result = post(&http, &s1, "accounts/devices/lookup", &lookup).await?;
            ensure!(
                serde_json::from_value::<DeviceRoster>(result["roster"].clone())? == peer.roster,
                "directory returned a different roster"
            );
            let mut device = bootstrap.clone();
            device["device_identity"] = json!(identity);
            device["certificate"] = json!(cert);
            device["root_contact"] = json!(own.roster.root_contact);
            device["roster"] = json!(own.roster);
            device["peer_contact"] = json!(peer.roster.root_contact);
            device["peer_roster"] = json!(peer.roster);
            save(&output, &format!("{}.json", cert.device_id), &device)?;
        }
    }
    drop((u, v, admin, keys));
    save(&output, "bootstrap.json", &bootstrap)?;
    let mut ready = bootstrap;
    ready["s1_url"] = json!(s1.url);
    ready["s2_url"] = json!(s2.url);
    ready["config"] = json!(config);
    ready["db_root"] = json!(etcd.root);
    ready["replicated_head"] = json!(head);
    ready["pid"] = json!(std::process::id());
    save(&output, "ready.json", &ready)?;
    let stop = output.join("stop");
    while !stop.try_exists()? && now_ms() + 10_000 < config.not_after.0 {
        ensure!(
            !tasks
                .0
                .iter()
                .chain(&s1.tasks)
                .chain(&s2.tasks)
                .any(JoinHandle::is_finished),
            "fixture task stopped prematurely"
        );
        tokio::time::sleep(Duration::from_millis(250)).await;
    }
    s1.tasks[0].abort();
    s2.tasks[0].abort();
    let final_head = finish_replication(&s1, &s2).await?;
    save(
        &output,
        "stopped.json",
        &json!({
            "replicated_head": final_head, "cluster_id": config.cluster_id, "stopped_at_ms": now_ms()
        }),
    )?;
    Ok(())
}
