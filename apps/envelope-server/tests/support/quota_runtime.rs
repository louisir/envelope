use super::*;
use envelope_server::ha::{business, coordinator::{CapacityLimits}, control::{Change}};

async fn usage(node:&HttpNode,recipient:&Identity)->Result<(u64,u64)> {
    let key=format!("usage/{}",sha256_b64(recipient.public.key_id.as_bytes()));
    let snapshot=node.coordinator.control.snapshot(&[&key,"usage/global"]).await?;
    let read=|key:&str|->Result<u64> { Ok(snapshot.entries.get(key).map(|e|serde_json::from_slice::<Value>(&e.value))
        .transpose()?.and_then(|v|v["count"].as_u64()).unwrap_or(0)) };
    Ok((read(&key)?,read("usage/global")?))
}
pub(super) fn receipt(config:&ClusterConfigV2,recipient:&Identity,binding:&EnvelopeBinding,outcome:RecipientOutcome,sequence:u64)->Result<SignedRequest> {
    let id=format!("receipt-{}-{sequence}",binding.operation_id);
    let mut result=RecipientResult {version:2,sender_key_id:binding.sender_key_id.clone(),recipient_key_id:binding.recipient_key_id.clone(),
        envelope_id:binding.envelope_id.clone(),envelope_sha256:binding.envelope_sha256.clone(),outcome,
        reason_code:if outcome==RecipientOutcome::Delivered {String::new()} else {"TEST_REJECTION".into()},
        received_at:now_ms().into(),result_id:id.clone(),result_sequence:sequence.into(),signature:String::new()};
    result.sign(&recipient.signing_secret)?;
    request(config,recipient,RequestKind::RecordResult,&id,json!({"result":result,"recipient_contact":recipient.public}))
}

#[test]
#[ignore="requires ETCD_BIN; isolated real two-replica quota lifecycle and migration"]
fn quota_releases_once_survives_failover_and_migrates_legacy()->Result<()> {
    // This debug-build driver retains many signed fixtures and concurrent
    // command futures. Give the test driver explicit stack space on Windows;
    // the product HTTP runtime and request limits are unchanged.
    std::thread::Builder::new().name("quota-lifecycle-driver".into()).stack_size(16*1024*1024)
        .spawn(||->Result<()> {
            tokio::runtime::Builder::new_multi_thread().enable_all().worker_threads(4)
                .build()?.block_on(Box::pin(quota_lifecycle()))
        })?.join().map_err(|_|anyhow::anyhow!("quota test driver panicked"))?
}

async fn quota_lifecycle()->Result<()> {
    let etcd=EtcdCluster::start()?;
    let admin=Identity::generate("administrator"); let key1=Identity::generate("node1"); let key2=Identity::generate("node2");
    let mut config=ClusterConfigV2 {protocol_version:2,cluster_id:format!("quota-{}",etcd.root.file_name().unwrap().to_string_lossy()),
        control_generation:1.into(),config_epoch:1.into(),business_nodes:vec![
            BusinessNode {node_id:"S1".into(),public_url:"https://s1.example.test/".into(),signing_public:key1.public.signing_public.clone(),node_incarnation:"S1-disk-1".into()},
            BusinessNode {node_id:"S2".into(),public_url:"https://s2.example.test/".into(),signing_public:key2.public.signing_public.clone(),node_incarnation:"S2-disk-1".into()}],
        control_node_ids:vec!["Q".into(),"S1".into(),"S2".into()],issued_at:(now_ms()-1000).into(),not_after:(now_ms()+3_600_000).into(),signature:String::new()};
    config.sign(&admin.signing_secret)?;
    let limits=CapacityLimits {mailbox_messages:2,mailbox_bytes:4096,global_bytes:8192,database_bytes:64*1024*1024};
    let [s1,s2]=serve_pair(&etcd,&config,&admin,[&key1,&key2],limits.clone()).await?;
    let session=Arc::new(s1.coordinator.control.try_acquire("S1","S1-disk-1","quota-session-0000001").await?.context("leader")?);
    *s1.coordinator.session.write().await=Some(session.clone());
    ensure!(s1.coordinator.control.publish_ready(&session,0,ServiceMode::Normal).await?);
    let http=reqwest::Client::builder().no_proxy().timeout(Duration::from_secs(12)).build()?;
    let alice=Identity::generate("Alice");let bob=Identity::generate("Bob");
    register(&http,&s1,&config,&alice).await?;register(&http,&s1,&config,&bob).await?;
    let (first,b1,bytes1)=store_request(&config,&alice,&bob,101)?;
    let (second,b2,_)=store_request(&config,&alice,&bob,102)?;
    s1.coordinator.submit(&first).await?;s1.coordinator.submit(&second).await?;
    let (third,b3,_)=store_request(&config,&alice,&bob,103)?;
    ensure!(s1.coordinator.submit(&third).await.err().context("expected rejection")?.to_string().contains("RATE_LIMITED"));
    ensure!(usage(&s1,&bob).await?==(2,2));
    s1.coordinator.record_result(&receipt(&config,&bob,&b1,RecipientOutcome::Deferred,1)?).await?;
    ensure!(usage(&s1,&bob).await?==(2,2),"deferred released quota");
    let delivered=receipt(&config,&bob,&b1,RecipientOutcome::Delivered,2)?;
    s1.coordinator.record_result(&delivered).await?;s1.coordinator.record_result(&delivered).await?;
    ensure!(s1.coordinator.record_result(&receipt(&config,&bob,&b1,RecipientOutcome::Delivered,3)?).await.is_err(),
        "a different result after terminal delivery must be rejected");
    ensure!(usage(&s1,&bob).await?==(1,1),"terminal retry released twice");
    s1.coordinator.submit(&third).await?;
    s1.coordinator.record_result(&receipt(&config,&bob,&b2,RecipientOutcome::Rejected,1)?).await?;
    s1.coordinator.record_result(&receipt(&config,&bob,&b3,RecipientOutcome::Delivered,1)?).await?;
    ensure!(usage(&s1,&bob).await?==(0,0));

    // Total lifetime traffic exceeds the configured outstanding-message limit.
    for counter in 104..110 {
        let (req,binding,_)=store_request(&config,&alice,&bob,counter)?;
        s1.coordinator.submit(&req).await?;
        s1.coordinator.record_result(&receipt(&config,&bob,&binding,RecipientOutcome::Delivered,1)?).await?;
    }
    ensure!(usage(&s1,&bob).await?==(0,0));
    s1.coordinator.submit(&first).await?;
    ensure!(usage(&s1,&bob).await?==(0,0),"replayed store recharged terminal body");

    // Results which precede ciphertext neither decrement nor reserve quota.
    let (p2p,bp,_)=store_request(&config,&alice,&bob,110)?;
    s1.coordinator.record_result(&receipt(&config,&bob,&bp,RecipientOutcome::Delivered,1)?).await?;
    s1.coordinator.submit(&p2p).await?;
    ensure!(usage(&s1,&bob).await?==(0,0));

    // Reservation survives single-copy staging; a quorum-only result is not
    // enough to release it until the terminal business decision has two ACKs.
    let (stage_request,bs,_)=store_request(&config,&alice,&bob,111)?;
    let (staged,_)=s1.coordinator.stage(&stage_request).await?;
    s1.coordinator.stage(&stage_request).await?;
    ensure!(usage(&s1,&bob).await?==(1,1));
    let stage_result=receipt(&config,&bob,&bs,RecipientOutcome::Delivered,1)?;
    let unused=std::net::TcpListener::bind("127.0.0.1:0")?;
    let unavailable=format!("http://{}",unused.local_addr()?);drop(unused);
    let degraded=Coordinator::new(config.clone(),"S1".into(),s1.coordinator.store.clone(),
        open_control(&etcd.endpoints,&config).await?,http.clone(),unavailable,key1.signing_secret.clone())?
        .with_capacity(limits.clone())?;
    *degraded.session.write().await=Some(session.clone());
    ensure!(degraded.record_result(&stage_result).await?["status"]=="staged_single");
    ensure!(usage(&s1,&bob).await?==(1,1),"quorum-only result prematurely released reservation");
    s1.coordinator.record_result(&stage_result).await?;
    ensure!(usage(&s1,&bob).await?==(0,0));
    s1.coordinator.submit(&stage_request).await?;
    ensure!(usage(&s1,&bob).await?==(0,0),"stage upgrade recharged terminal delivery");
    ensure!(staged.byte_len>0);

    // Expired staged body can be retired even if its sole data disk was lost:
    // signed control metadata becomes a dual-replica expiry tombstone.
    let (short,mut bx,_)=store_request(&config,&alice,&bob,112)?;
    bx.not_after=(now_ms()+1200).into();
    let mut body:Value=serde_json::from_slice(&short.decoded_body(12*1024*1024)?)?;body["binding"]=json!(bx);
    let short=request(&config,&alice,RequestKind::StoreEnvelope,&bx.operation_id,body)?;
    let (expired_stage,_)=s1.coordinator.stage(&short).await?;
    // A failed upgrade replaces the operation guard with a pending attempt;
    // expiry must still preserve the authoritative original staged proof.
    ensure!(degraded.submit(&short).await.is_err());
    // Erase only this isolated, uncommitted stage's local payload. The peer
    // never received it; expiry must work from authenticated reservation metadata.
    async fn remove_payload(node:&HttpNode,stage:&envelope_server::ha::coordinator::Staged)->Result<()> {
        use sqlx::Connection;
        let mut db=sqlx::SqliteConnection::connect_with(&sqlx::sqlite::SqliteConnectOptions::new()
            .filename(node.coordinator.store.path())).await?;
        sqlx::query("DELETE FROM ha_prepared WHERE attempt_id=?").bind(&stage.attempt_id).execute(&mut db).await?;
        sqlx::query("DELETE FROM ha_payloads WHERE payload_hash=?").bind(&stage.payload_hash).execute(&mut db).await?;
        Ok(())
    }
    remove_payload(&s1,&expired_stage).await?;
    tokio::time::sleep(Duration::from_millis(1250)).await;
    s1.coordinator.expire_staged(&expired_stage).await?;
    ensure!(usage(&s1,&bob).await?==(0,0));
    ensure!(s1.coordinator.store.object(&expired_stage.object_key).await?.context("expiry tombstone")?.terminal);
    let expired_receipt=s1.coordinator.receipt_for(&bx).await?;
    expired_receipt.verify(&config,&bx)?;
    ensure!(expired_receipt.storage_state==StorageState::StagedSingle && expired_receipt.delivery_state==DeliveryState::Expired,
        "staged expiry fabricated dual-copy ciphertext storage");
    ensure!(s1.coordinator.control.snapshot(&[&format!("staged/{}",expired_stage.object_key)]).await?.entries.is_empty());

    // An interrupted promotion can also be followed by a delivered proof
    // before the staged body reaches its deadline. Keep that proof, preserve
    // storage at staged_single and avoid synthesizing an expiry result.
    let (short,mut delivered_binding,_)=store_request(&config,&alice,&bob,124)?;
    delivered_binding.not_after=(now_ms()+5000).into();
    let mut body:Value=serde_json::from_slice(&short.decoded_body(12*1024*1024)?)?;
    body["binding"]=json!(delivered_binding);
    let short=request(&config,&alice,RequestKind::StoreEnvelope,&delivered_binding.operation_id,body)?;
    let (delivered_stage,_)=s1.coordinator.stage(&short).await?;
    s1.coordinator.record_result(&receipt(&config,&bob,&delivered_binding,RecipientOutcome::Deferred,1)?).await?;
    let delivered_proof=receipt(&config,&bob,&delivered_binding,RecipientOutcome::Delivered,2)?;
    ensure!(degraded.submit(&short).await.is_err());
    ensure!(degraded.record_result(&delivered_proof).await?["status"]=="staged_single");
    ensure!(usage(&s1,&bob).await?==(1,1),"inbox proof released the stage too early");
    remove_payload(&s1,&delivered_stage).await?;
    let missing_body=request(&config,&alice,RequestKind::DeliveryStatus,"status-after-body-loss",json!({"bindings":[delivered_binding]}))?;
    let reply:DeliveryStatusResponseV2=serde_json::from_value(post(&http,&s1,"delivery/status",&missing_body).await?)?;
    let item=reply.items.first().context("missing delivered proof")?;
    ensure!(item.result.as_ref().is_some_and(|r|r.outcome==RecipientOutcome::Delivered));
    item.receipt.as_ref().context("missing signed staged receipt")?.verify(&config,&delivered_binding)?;
    tokio::time::sleep(Duration::from_millis(delivered_binding.not_after.0.saturating_sub(now_ms())+50)).await;
    s1.coordinator.expire_staged(&delivered_stage).await?;
    let proof=s1.coordinator.receipt_for(&delivered_binding).await?;
    proof.verify(&config,&delivered_binding)?;
    ensure!(proof.storage_state==StorageState::StagedSingle && proof.expiry_evidence.is_none());
    ensure!(s1.coordinator.result_for(&delivered_binding).await?.is_some_and(|r|r.outcome==RecipientOutcome::Delivered));
    ensure!(usage(&s1,&bob).await?==(0,0));
    // The detached record still contains Deferred(1). Even without the
    // control overlay, the committed mailbox has the newer Delivered(2).
    let inbox=format!("result_inbox/{}",delivered_stage.object_key);
    ensure!(s1.coordinator.control.guarded_txn(&session,true,&[],&[Change::Delete(inbox)]).await?);
    let conflicting=receipt(&config,&bob,&delivered_binding,RecipientOutcome::Rejected,3)?;
    ensure!(s1.coordinator.submit(&conflicting).await.is_err(),"business prepare used stale Deferred");
    ensure!(s1.coordinator.record_result(&conflicting).await.is_err(),"inbox accepted a second terminal");
    let status=request(&config,&alice,RequestKind::DeliveryStatus,"status-new-terminal",json!({"bindings":[delivered_binding]}))?;
    let statuses:DeliveryStatusResponseV2=serde_json::from_value(post(&http,&s1,"delivery/status",&status).await?)?;
    let latest=statuses.items[0].result.as_ref().context("missing newer terminal")?;
    ensure!(latest.outcome==RecipientOutcome::Delivered && latest.result_sequence.0==2);

    // A quorum-only result before any submission binds the original hash,
    // even when the data replica has yet to receive the result.
    let (pending_body,pending_binding,_)=store_request(&config,&alice,&bob,125)?;
    let mut conflict=pending_binding.clone();
    conflict.envelope_sha256=sha256_b64(b"other content");
    let pending_proof=receipt(&config,&bob,&conflict,RecipientOutcome::Deferred,1)?;
    ensure!(degraded.record_result(&pending_proof).await?["status"]=="staged_single");
    ensure!(s1.coordinator.stage(&pending_body).await.is_err());
    ensure!(s1.coordinator.submit(&pending_body).await.is_err());
    ensure!(s1.coordinator.record_result(&receipt(&config,&bob,&pending_binding,RecipientOutcome::Delivered,2)?).await.is_err());
    ensure!(usage(&s1,&bob).await?==(0,0));

    // Ordinary dual-copy expiry also frees the reservation exactly once.
    let (short,mut bx,_)=store_request(&config,&alice,&bob,113)?;
    bx.not_after=(now_ms()+2000).into();
    let mut body:Value=serde_json::from_slice(&short.decoded_body(12*1024*1024)?)?;body["binding"]=json!(bx);
    s1.coordinator.submit(&request(&config,&alice,RequestKind::StoreEnvelope,&bx.operation_id,body)?).await?;
    tokio::time::sleep(Duration::from_millis(bx.not_after.0.saturating_sub(now_ms())+50)).await;
    s1.coordinator.expire_due("",100).await?;s1.coordinator.expire_due("",100).await?;
    ensure!(usage(&s1,&bob).await?==(0,0));

    // Emulate an old-version terminal row whose cumulative counters were not
    // released. No business data or signed decision is rewritten for migration.
    let mail=business::mail_key(&b1)?;let ledger=format!("quota/{}",sha256_b64(mail.as_bytes()));
    let mailbox=format!("usage/{}",sha256_b64(bob.public.key_id.as_bytes()));
    let legacy=serde_json::to_vec(&json!({"count":1,"bytes":bytes1.len()}))?;
    ensure!(s1.coordinator.control.guarded_txn(&session,true,&[],&[
        Change::Delete(ledger),Change::Put(mailbox.clone(),legacy.clone()),Change::Put("usage/global".into(),legacy)]).await?);
    s1.coordinator.reclaim_terminal_quota("",100).await?;
    s1.coordinator.reclaim_terminal_quota("",100).await?;
    ensure!(usage(&s1,&bob).await?==(0,0),"legacy migration was not idempotent");

    let (pending,bf,_)=store_request(&config,&alice,&bob,114)?;
    s1.coordinator.submit(&pending).await?;
    let route=create_device_endpoint_update(&alice,"test-device","staged-ticket","staged-session",2,1800)?;
    let temporary=request(&config,&alice,RequestKind::RegisterRoute,"temporary-register",
        json!({"owner_contact":alice.public,"endpoint":route,"expected_version":"1"}))?;
    s1.coordinator.stage(&temporary).await?;
    let lookup=request(&config,&bob,RequestKind::LookupRoute,"lookup-route",
        json!({"owner_key_id":alice.public.key_id,"device_id":"test-device"}))?;
    let overlay=post(&http,&s1,"routes/lookup",&lookup).await?;
    ensure!(overlay["endpoint"]==json!(route) && overlay["object_version"]=="1");
    let head=s1.coordinator.control.snapshot(&[]).await?.head_index;
    s2.coordinator.catch_up(head).await?;
    s1.coordinator.control.release(&session).await?;
    *s1.coordinator.session.write().await=None;
    let next=Arc::new(s2.coordinator.control.try_acquire("S2","S2-disk-1","quota-session-0000002").await?.context("new leader")?);
    *s2.coordinator.session.write().await=Some(next.clone());
    ensure!(s2.coordinator.control.publish_ready(&next,head,ServiceMode::Normal).await?);
    let old=post(&http,&s2,"routes/lookup",&lookup).await?;
    ensure!(old["endpoint"]!=json!(route) && old["object_version"]=="1","inherited old leader's staged route");
    let current=create_device_endpoint_update(&alice,"test-device","current-ticket","current-session",3,1800)?;
    let fresh=request(&config,&alice,RequestKind::RegisterRoute,"fresh-register",
        json!({"owner_contact":alice.public,"endpoint":current,"expected_version":"1"}))?;
    ensure!(post(&http,&s2,"devices/register",&fresh).await?["object_version"]=="2",
        "temporary ticket blocked a fresh registration");
    ensure!(post(&http,&s2,"routes/lookup",&lookup).await?["endpoint"]==json!(current));
    ensure!(usage(&s2,&bob).await?==(1,1));
    s2.coordinator.record_result(&receipt(&config,&bob,&bf,RecipientOutcome::Delivered,1)?).await?;
    s2.coordinator.submit(&pending).await?;
    ensure!(usage(&s2,&bob).await?==(0,0),"switch lost quota ledger");

    // Different node policies cannot silently grant a larger quota after switch.
    let mut different=limits.clone();different.mailbox_messages=3;
    let other=Coordinator::new(config.clone(),"S2".into(),s2.coordinator.store.clone(),
        open_control(&etcd.endpoints,&config).await?,http.clone(),s1.url.clone(),key2.signing_secret.clone())?
        .with_capacity(different)?;
    *other.session.write().await=Some(next.clone());
    ensure!(other.barrier().await.err().context("expected rejection")?.to_string().contains("capacity policy mismatch"));

    let contenders=[store_request(&config,&alice,&bob,117)?,store_request(&config,&alice,&bob,118)?,store_request(&config,&alice,&bob,119)?];
    let (a,b,c)=tokio::join!(Box::pin(s2.coordinator.submit(&contenders[0].0)),
        Box::pin(s2.coordinator.submit(&contenders[1].0)),Box::pin(s2.coordinator.submit(&contenders[2].0)));
    let outcomes=[a,b,c];
    ensure!(outcomes.iter().filter(|r|r.is_ok()).count()==2,"concurrent submissions oversold or underused the two-slot quota");
    ensure!(usage(&s2,&bob).await?==(2,2));
    for (outcome,(_,binding,_)) in outcomes.iter().zip(&contenders) {
        if outcome.is_ok() {s2.coordinator.record_result(&receipt(&config,&bob,binding,RecipientOutcome::Delivered,1)?).await?;}
        else {ensure!(outcome.as_ref().err().unwrap().to_string().contains("RATE_LIMITED"));}
    }
    ensure!(usage(&s2,&bob).await?==(0,0));

    fn sized(config:&ClusterConfigV2,sender:&Identity,recipient:&Identity,id:u64)->Result<(SignedRequest,EnvelopeBinding)> {
        let (req,mut binding,_)=store_request(config,sender,recipient,id)?;
        let bytes=vec![42u8;3500];binding.envelope_sha256=sha256_b64(&bytes);
        let mut body:Value=serde_json::from_slice(&req.decoded_body(12*1024*1024)?)?;
        body["binding"]=json!(binding);body["envelope_b64"]=json!(encode_bytes(&bytes));
        Ok((request(config,sender,RequestKind::StoreEnvelope,&binding.operation_id,body)?,binding))
    }
    let carol=Identity::generate("Carol");let dave=Identity::generate("Dave");
    register(&http,&s2,&config,&carol).await?;register(&http,&s2,&config,&dave).await?;
    let (large,lb)=sized(&config,&alice,&bob,120)?;s2.coordinator.submit(&large).await?;
    let (too_many_bytes,_)=sized(&config,&alice,&bob,121)?;
    ensure!(s2.coordinator.submit(&too_many_bytes).await.err().context("expected mailbox byte limit")?.to_string().contains("RATE_LIMITED"));
    let (large_c,lc)=sized(&config,&alice,&carol,122)?;s2.coordinator.submit(&large_c).await?;
    let (large_d,ld)=sized(&config,&alice,&dave,123)?;
    ensure!(s2.coordinator.submit(&large_d).await.err().context("expected global byte limit")?.to_string().contains("RATE_LIMITED"));
    s2.coordinator.record_result(&receipt(&config,&bob,&lb,RecipientOutcome::Delivered,1)?).await?;
    s2.coordinator.submit(&large_d).await?;
    s2.coordinator.record_result(&receipt(&config,&carol,&lc,RecipientOutcome::Delivered,1)?).await?;
    s2.coordinator.record_result(&receipt(&config,&dave,&ld,RecipientOutcome::Delivered,1)?).await?;
    let counters=s2.coordinator.control.snapshot(&["usage/global"]).await?;
    let global:Value=serde_json::from_slice(&counters.entries["usage/global"].value)?;
    ensure!(global["count"]==0 && global["bytes"]==0,"byte accounting leaked after terminal results");

    // Storage pressure rejects new payloads before durable prepare, but leaves
    // enough protocol access for receipts/expiry and eventual quota release.
    let (last,bl,_)=store_request(&config,&alice,&bob,115)?;
    s2.coordinator.submit(&last).await?;
    {
        use sqlx::Connection;
        let mut db=sqlx::SqliteConnection::connect_with(&sqlx::sqlite::SqliteConnectOptions::new()
            .filename(s2.coordinator.store.path())).await?;
        sqlx::query("CREATE TABLE quota_test_padding (bytes BLOB)").execute(&mut db).await?;
        sqlx::query("INSERT INTO quota_test_padding VALUES (zeroblob(67108864))").execute(&mut db).await?;
    }
    let (over,_,_)=store_request(&config,&alice,&bob,116)?;
    ensure!(s2.coordinator.submit(&over).await.err().context("expected storage pressure rejection")?
        .to_string().contains("retained database capacity"));
    let new_actor=Identity::generate("New actor");
    let endpoint=create_device_endpoint_update(&new_actor,"new-phone","new-ticket","new-session",1,1800)?;
    let registration=request(&config,&new_actor,RequestKind::RegisterRoute,"new-register",
        json!({"owner_contact":new_actor.public,"endpoint":endpoint,"expected_version":"0"}))?;
    ensure!(s2.coordinator.submit(&registration).await.err().context("metadata bypassed retained budget")?
        .to_string().contains("retained database capacity"));
    s2.coordinator.record_result(&receipt(&config,&bob,&bl,RecipientOutcome::Delivered,1)?).await?;
    ensure!(usage(&s2,&bob).await?==(0,0));
    let final_head=finish_replication(&s1,&s2).await?;

    std::fs::write(etcd.root.join("quota-verified.json"),serde_json::to_vec_pretty(&json!({
        "both_applied_head":final_head,
        "outstanding_not_lifetime":true,"deferred_retains":true,"terminal_releases_once":true,
        "result_before_body":true,"stage_upgrade_once":true,"staged_expiry":true,"replicated_expiry":true,
        "legacy_terminal_migration":true,"failover_ledger":true,"policy_mismatch_rejected":true,
        "staged_expiry_without_body":true,"quorum_only_result_retains_quota":true,"storage_budget_preserves_terminal_progress":true,
        "concurrent_admission_fenced":true,"mailbox_and_global_bytes_reusable":true,
        "app_device_acceptance":false,"limits":limits}))?)?;
    println!("Quota runtime evidence: {}",etcd.root.display());
    Ok(())
}

