//! Real CAS conflict on an isolated account, then refresh and re-authorize.
use super::*;
use envelope_server::ha::multi_device::lookup_roster;

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
#[ignore = "requires ETCD_BIN and isolated loopback"]
async fn roster_race() -> Result<()> {
    exercise_devices(DeviceCase::RosterRace).await
}

async fn compare(a: &HttpNode, b: &HttpNode, expected: &DeviceRoster) -> Result<()> {
    finish_replication(a, b).await?;
    for node in [a, b] {
        let state =
            lookup_roster(&node.coordinator.store, &expected.root_contact.key_id, "").await?;
        ensure!(state["object_version"] == expected.roster_version.to_string());
        ensure!(
            state["roster"] == serde_json::to_value(expected)?,
            "roster differs on replica"
        );
    }
    Ok(())
}

async fn outcome(response: reqwest::Response) -> Result<(u16, String)> {
    let status = response.status().as_u16();
    let body = response.json::<Value>().await?;
    Ok((status, body["code"].as_str().unwrap_or_default().to_owned()))
}

pub(super) async fn exercise(
    http: &reqwest::Client,
    s1: &HttpNode,
    s2: &HttpNode,
    config: &ClusterConfigV2,
    out: &Path,
) -> Result<()> {
    let now = now_ms();
    let root = Identity::generate("roster-lab");
    let other: Identity = serde_json::from_slice(&serde_json::to_vec(&root)?)?;
    let devices = (0..9)
        .map(|n| device(&root, &format!("desk-{n}"), now).map(|d| d.1))
        .collect::<Result<Vec<_>>>()?;
    let list = |v, active: Vec<DeviceCertificate>, revoked| {
        multidevice::create_roster(&root, v, active, revoked, now, now + 86_400_000)
    };
    let sign = |who: &Identity, op: &str, r: &DeviceRoster, expected: u64| {
        request(
            config,
            who,
            RequestKind::PublishDeviceRoster,
            op,
            json!({"roster":r,"expected_version":expected.to_string()}),
        )
    };
    let post_list = |req: SignedRequest| {
        http.post(format!("{}/v2/accounts/devices", s1.url))
            .json(&req)
            .send()
    };
    let first = list(1, devices[..1].to_vec(), vec![])?;
    let left = list(2, devices[..2].to_vec(), vec![])?;
    let right = list(2, vec![devices[0].clone(), devices[2].clone()], vec![])?;
    let conflict = (409, "ID_CONFLICT".to_owned());
    let stale = (409, "OBJECT_VERSION_CONFLICT".to_owned());
    ensure!(outcome(post_list(sign(&root, "skip-first", &left, 0)?).await?).await? == conflict);
    publish(http, s1, config, &root, &first, 0).await?;
    compare(s1, s2, &first).await?;
    let a = post_list(sign(&root, "approve-left", &left, 1)?);
    let b = post_list(sign(&other, "approve-right", &right, 1)?);
    let (l, r) = tokio::join!(a, b);
    let results = [outcome(l?).await?, outcome(r?).await?];
    println!("Concurrent decisions {results:?}");
    ensure!(results.iter().filter(|x| x.0 == 200).count() == 1);
    let (winner, loser, index, missing) = if results[0].0 == 200 {
        (&left, &right, 1, 2)
    } else {
        (&right, &left, 0, 1)
    };
    ensure!(results[index] == stale || results[index] == conflict || results[index].0 == 503);
    compare(s1, s2, winner).await?;
    ensure!(outcome(post_list(sign(&root, "stale-second", loser, 1)?).await?).await? == stale);
    let skipped = list(4, devices[..3].to_vec(), vec![])?;
    ensure!(outcome(post_list(sign(&root, "skip-third", &skipped, 2)?).await?).await? == conflict);
    compare(s1, s2, winner).await?;
    let fresh = lookup_roster(&s1.coordinator.store, &root.public.key_id, "").await?;
    let mut active: Vec<DeviceCertificate> =
        serde_json::from_value(fresh["roster"]["devices"].clone())?;
    for n in 3..=8 {
        active.push(devices[if n == 3 { missing } else { n - 1 }].clone());
        let next = list(n as u64, active.clone(), vec![])?;
        publish(
            http,
            s1,
            config,
            if index == 0 { &root } else { &other },
            &next,
            n as u64 - 1,
        )
        .await?;
        compare(s1, s2, &next).await?;
    }
    ensure!(list(9, devices.clone(), vec![]).is_err());
    let eight = list(8, active.clone(), vec![])?;
    compare(s1, s2, &eight).await?;
    let retired = active.remove(0);
    let omitted = list(9, active.clone(), vec![])?;
    ensure!(
        outcome(post_list(sign(&root, "forget-revocation", &omitted, 8)?).await?).await?
            == conflict
    );
    compare(s1, s2, &eight).await?;
    let revoked = vec![retired.device_id.clone()];
    let ninth = list(9, active.clone(), revoked.clone())?;
    publish(http, s1, config, &root, &ninth, 8).await?;
    compare(s1, s2, &ninth).await?;
    ensure!(multidevice::verify_active_certificate(&devices[8], &ninth, now).is_err());
    active.push(devices[8].clone());
    let tenth = list(10, active.clone(), revoked.clone())?;
    publish(http, s1, config, &root, &tenth, 9).await?;
    compare(s1, s2, &tenth).await?;
    ensure!(multidevice::verify_active_certificate(&retired, &tenth, now).is_err());
    let rollback = list(11, active.clone(), vec![])?;
    ensure!(
        outcome(post_list(sign(&root, "forget-old-revocation", &rollback, 10)?).await?).await?
            == conflict
    );
    let mut ids = (0..256).map(|i| format!("past-{i}")).collect::<Vec<_>>();
    list(11, active.clone(), ids.clone())?;
    ids.push("one-too-many".into());
    ensure!(list(11, active.clone(), ids).is_err());
    let duplicate = device(&root, &active[0].device_id, now)?.1;
    ensure!(list(11, vec![active[0].clone(), duplicate], vec![]).is_err());
    // A distinct ID with the same key, independently signed by this test root.
    let (device_key, mut pair) =
        multidevice::generate_device("device".into(), "desk-first".into(), 1, now, 600)?;
    let original =
        multidevice::authorize_device(&root, &pair, &pair.challenge, now, now + 86_400_000)?;
    pair.device_id = "desk-second".into();
    let mut unsigned = serde_json::to_value(&pair)?;
    unsigned.as_object_mut().unwrap().remove("signature");
    pair.signature = envelope_core::sign_context_payload(
        &device_key,
        "envelope/multidevice/v1/pairing-request",
        &serde_json::to_vec(&unsigned)?,
    )?;
    let reused =
        multidevice::authorize_device(&root, &pair, &pair.challenge, now, now + 86_400_000)?;
    for item in [&original, &reused] {
        multidevice::verify_certificate(item, &root.public, now)?;
    }
    ensure!(
        list(11, vec![original, reused], vec![])
            .unwrap_err()
            .to_string()
            .contains("duplicate device ID or device keys")
    );
    compare(s1, s2, &tenth).await?;
    std::fs::write(
        out.join("roster-verified.json"),
        serde_json::to_vec_pretty(&json!({
            "decisions":results,"stale":stale,"initial_gap_denied":true,"update_gap_denied":true,
            "consecutive_both_replicas":10,"active_count":8,"ninth_denied":true,
            "missing_revocation_denied":true,"revocation_rollback_denied":true,"replacement_active":true,
            "revoked_256_ok_257_denied":true,"duplicate_id_denied":true,"reused_key_denied":true,
            "physical_clients":false
        }))?,
    )?;
    println!("Roster evidence: {}", out.display());
    Ok(())
}
