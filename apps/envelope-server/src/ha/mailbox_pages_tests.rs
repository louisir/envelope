//! Real signed requests, two disposable SQLite replicas and an isolated etcd
//! namespace. Run explicitly with ETCD_ENDPOINTS set to a test cluster.
use super::*;
use envelope_core::{Identity, encode_bytes};
use std::collections::BTreeMap;

fn signed(
    c: &Coordinator, actor: &Identity, kind: RequestKind, id: &str, body: &impl serde::Serialize,
) -> Result<SignedRequest> {
    let bytes = serde_json::to_vec(body)?;
    let mut auth = RequestAuth {
        protocol_version: 2, cluster_id: c.config.cluster_id.clone(),
        control_generation: 1.into(), config_epoch: 1.into(), actor_id: actor.public.key_id.clone(),
        operation_id: id.into(), nonce: format!("page-request-{id}-{}", now_ms()),
        requested_at: now_ms().into(), request_kind: kind, body_sha256: sha256_b64(&bytes), signature: String::new(),
    };
    auth.sign(&actor.signing_secret)?;
    Ok(SignedRequest { auth, body_b64: encode_bytes(&bytes) })
}

async fn store_mail(
    c: &Coordinator, sender: &Identity, to: &Identity, n: u8, size: usize,
) -> Result<StoreEnvelopeBody> {
    let ciphertext = vec![n; size];
    let binding = EnvelopeBinding {
        operation_id: format!("store-{n}"), envelope_id: format!("item-{n}"),
        sender_key_id: sender.public.key_id.clone(), recipient_key_id: to.public.key_id.clone(),
        envelope_sha256: sha256_b64(&ciphertext), not_after: (now_ms()+900_000).into(),
    };
    let body = StoreEnvelopeBody {
        binding, envelope_b64: encode_bytes(&ciphertext), sender_contact: sender.public.clone(),
        created_at: now_ms().into(),
    };
    c.submit(&signed(c, sender, RequestKind::StoreEnvelope, &body.binding.operation_id, &body)?).await?;
    Ok(body)
}

async fn pull(c: &Coordinator, actor: &Identity, cursor: Option<String>, limit: u32) -> Result<PullMailboxResponseV2> {
    let request = signed(c, actor, RequestKind::PullMailbox, "page-read", &PullMailboxBody { limit, cursor })?;
    let path = format!("mailbox/{}/pull", actor.public.key_id);
    Ok(serde_json::from_value(command_inner(c, &path, request).await?)?)
}

#[tokio::test]
#[ignore = "requires ETCD_ENDPOINTS for isolated two-replica mailbox pagination"]
async fn signed_pages_keep_order_receipts_and_terminal_filter_across_100_items() -> Result<()> {
    let endpoints: Vec<_> = std::env::var("ETCD_ENDPOINTS")?.split(',').map(str::to_owned).collect();
    let (stamp, root) = crate::test_workspace::reserve("ha-mailbox-tests");
    let admin = Identity::generate("admin");
    let keys = [Identity::generate("S1"), Identity::generate("S2")];
    let mut config = ClusterConfigV2 {
        protocol_version: 2, cluster_id: format!("mailbox-test-{stamp}"),
        control_generation: 1.into(), config_epoch: 1.into(),
        business_nodes: keys.iter().enumerate().map(|(i, k)| BusinessNode {
            node_id: format!("S{}", i+1), public_url: format!("https://s{}.example.test/", i+1),
            signing_public: k.public.signing_public.clone(), node_incarnation: format!("s{}-disk-1", i+1),
        }).collect(),
        control_node_ids: vec!["Q".into(),"S1".into(),"S2".into()],
        issued_at: (now_ms()-1000).into(), not_after: (now_ms()+3_600_000).into(), signature: String::new(),
    };
    config.sign(&admin.signing_secret)?;
    let control = Control::connect(&endpoints, &config, None).await?;
    control.initialize().await?;
    let peer = tokio::net::TcpListener::bind("127.0.0.1:0").await?;
    let peer_url = format!("http://{}", peer.local_addr()?);
    let client = reqwest::Client::builder().no_proxy().timeout(Duration::from_secs(10)).build()?;
    let node = async |id: &str, key: &Identity, url: String| {
        let store = V2Store::open(&root.join(format!("{id}.sqlite3")), DatabaseIdentity {
            cluster_id: config.cluster_id.clone(), control_generation: 1,
            node_id: id.into(), node_incarnation: config.node(id)?.node_incarnation.clone(),
        }).await?;
        Coordinator::new(config.clone(), id.into(), store, control.clone(), client.clone(), url, key.signing_secret.clone())
    };
    let leader = node("S1", &keys[0], peer_url).await?;
    let follower = Arc::new(node("S2", &keys[1], "http://127.0.0.1:1".into()).await?);
    let router = internal_router(ApiState { coordinator: follower.clone(), development_loopback: true });
    let task = tokio::spawn(async move { axum::serve(peer, router).await.unwrap() });
    let session = Arc::new(control.try_acquire("S1", "s1-disk-1", "mailbox-test-session-00001").await?.context("test leader")?);
    *leader.session.write().await = Some(session.clone());
    ensure!(control.publish_ready(&session, 0, ServiceMode::Normal).await?);

    let sender = Identity::generate("sender");
    let recipient = Identity::generate("recipient");
    // This also registers the reader's contact. The reverse mail must not leak.
    store_mail(&leader, &recipient, &sender, 0, 96).await?;
    let mut expected = BTreeMap::new();
    for n in 1..=113 {
        let body = store_mail(&leader, &sender, &recipient, n, 96).await?;
        expected.insert(business::mail_key(&body.binding)?, body);
    }
    let actor = &recipient.public.key_id;
    let stale = leader.store.pending_mailbox(actor, "", 8).await?;
    let grouped = leader.try_pull_group(&session, actor, &stale, 8192).await?.context("expected fast path")?;
    ensure!(grouped.len() == 8);
    for item in &grouped {
        ensure!(item.receipt == leader.receipt_for(&item.binding).await?);
    }
    let binding = &grouped[3].binding;
    let mut delivered = RecipientResult {
        version: 2, sender_key_id: sender.public.key_id.clone(), recipient_key_id: actor.clone(),
        envelope_id: binding.envelope_id.clone(), envelope_sha256: binding.envelope_sha256.clone(),
        outcome: RecipientOutcome::Delivered, reason_code: String::new(), received_at: now_ms().into(),
        result_id: "delivered-item".into(), result_sequence: 1.into(), signature: String::new(),
    };
    delivered.sign(&recipient.signing_secret)?;
    let body = RecordResultBody { result: delivered, recipient_contact: recipient.public.clone() };
    leader.record_result(&signed(&leader, &recipient, RequestKind::RecordResult, "delivered-item", &body)?).await?;
    ensure!(leader.try_pull_group(&session, actor, &stale, 8192).await?.is_none());
    expected.remove(&business::mail_key(binding)?);
    let large = store_mail(&leader, &sender, &recipient, 114, 64*1024+1).await?;
    expected.insert(business::mail_key(&large.binding)?, large);
    ensure!(pull(&leader, &recipient, None, 51).await.is_err());
    let mut cursor = None;
    for page_size in [50, 50, 13] {
        let page = pull(&leader, &recipient, cursor, 50).await?;
        ensure!(page.items.len() == page_size);
        let mut last = None;
        for item in page.items {
            let (key, original) = expected.pop_first().context("unexpected extra message")?;
            ensure!(item.binding == original.binding && item.envelope_b64 == original.envelope_b64);
            item.receipt.verify(&config, &original.binding)?;
            last = Some(key);
        }
        cursor = page.next_cursor;
        ensure!(cursor == if expected.is_empty() { None } else { last });
    }
    ensure!(expected.is_empty());
    follower.catch_up(control.snapshot(&[]).await?.head_index).await?;
    control.release(&session).await?;
    ensure!(pull(&leader, &recipient, None, 50).await.is_err());
    task.abort();
    follower.store.close().await;
    leader.store.close().await;
    let mut client = etcd_client::Client::connect(endpoints, None).await?;
    client.delete(control.prefix(), Some(etcd_client::DeleteOptions::new().with_prefix())).await?;
    Ok(())
}
