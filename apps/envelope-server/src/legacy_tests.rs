use super::*;
use envelope_core::Identity;

#[path = "test_workspace.rs"]
mod test_workspace;

const FIRST: &str = "00000000-0000-0000-0000-000000000001";
const SECOND: &str = "00000000-0000-0000-0000-000000000002";

async fn state(limits: AntiAbuseLimits) -> AppState {
    // Multiple connections exercise SQLite write serialization, including ACKs
    // and submissions arriving concurrently through different HTTP handlers.
    let (_, directory) = test_workspace::reserve("legacy-server-tests");
    let path = directory.join("server.sqlite3");
    let pool = open_database(&path).await.unwrap();
    migrate(&pool).await.unwrap();
    AppState {
        pool,
        limits,
        submit_rate_limiter: Arc::default(),
        node_manifest: None,
        node_identity: None,
    }
}

#[test]
fn repeated_clock_ticks_never_reuse_a_test_database_directory() {
    let (_, parent) = test_workspace::reserve("legacy-server-tests");
    let directories: HashSet<_> = std::thread::scope(|scope| {
        (0..8)
            .map(|_| scope.spawn(|| test_workspace::reserve_from(&parent, 42).1))
            .collect::<Vec<_>>()
            .into_iter()
            .map(|worker| worker.join().unwrap())
            .collect()
    });
    assert_eq!(directories.len(), 8);
    assert!(directories.iter().all(|p| p.is_dir()));
}

fn registration(actor: &Identity, generation: u64) -> DeviceRegistrationRequest {
    DeviceRegistrationRequest {
        version: SERVER_PROTOCOL_VERSION,
        owner_contact: actor.public.clone(),
        endpoint: envelope_core::create_device_endpoint_update(
            actor, "phone", "ticket", "session", generation, 600,
        )
        .unwrap(),
    }
}

async fn register(state: &AppState, actor: &Identity) {
    let _ = register_device(State(state.clone()), Json(registration(actor, 1)))
        .await
        .unwrap();
}

fn message(
    sender: &Identity,
    recipient: &Identity,
    id: &str,
    byte: u8,
    ttl: u64,
) -> EnvelopeSubmitRequest {
    EnvelopeSubmitRequest::create(
        sender,
        &recipient.public.key_id,
        id,
        envelope_core::encode_bytes(&[byte; 64]),
        Some(ttl),
        now_unix_ms().unwrap(),
    )
    .unwrap()
}

async fn send(
    state: &AppState,
    request: EnvelopeSubmitRequest,
) -> AppResult<EnvelopeSubmitResponse> {
    submit_envelope(
        State(state.clone()),
        ConnectInfo("127.0.0.1:1001".parse().unwrap()),
        HeaderMap::new(),
        Json(request),
    )
    .await
    .map(|json| json.0)
}

fn sync_request(now: u128) -> NodeSyncPushRequest {
    NodeSyncPushRequest {
        version: SERVER_PROTOCOL_VERSION,
        source_node_id: "source".into(),
        manifest_id: "test".into(),
        manifest_epoch: 1,
        pushed_at_unix_ms: now,
        device_routes: vec![],
        mailbox_envelopes: vec![],
        delivery_receipts: vec![],
        mailbox_ack_tombstones: vec![],
        signature: String::new(),
    }
}

#[tokio::test]
async fn manifest_and_local_node_validity_are_rechecked_after_startup() {
    let mut state = state(AntiAbuseLimits::default()).await;
    let actor = Identity::generate("Local node");
    let node = NodeDescriptor {
        node_id: "local".into(),
        base_url: "https://local.example.test/".into(),
        public_key: actor.public.signing_public,
        capabilities: vec!["route".into(), "mailbox".into()],
        weight: 1,
        region: None,
        valid_until_unix_ms: 50,
    };
    state.node_identity = Some(Arc::new(NodeIdentity {
        node_id: node.node_id.clone(),
        signing_secret: actor.signing_secret,
    }));
    let mut manifest = NodeSetManifest {
        version: SERVER_PROTOCOL_VERSION,
        manifest_id: "manifest".into(),
        epoch: 1,
        valid_from_unix_ms: 10,
        valid_until_unix_ms: 100,
        prev_manifest_hash: None,
        nodes: vec![node],
        revoked_node_ids: Vec::new(),
        signature: String::new(),
    };
    state.node_manifest = Some(Arc::new(manifest.clone()));
    assert!(current_manifest(&state, 9).is_err());
    assert!(current_manifest(&state, 10).is_ok());
    assert!(current_manifest(&state, 50).is_err());
    manifest.revoked_node_ids.push("local".into());
    state.node_manifest = Some(Arc::new(manifest));
    assert!(current_manifest(&state, 20).is_err());
    state.node_identity = None;
    assert!(current_manifest(&state, 100).is_err());
}

#[tokio::test]
async fn unauthenticated_submissions_do_not_consume_sender_quota() {
    let state = state(AntiAbuseLimits {
        max_submit_per_sender_per_minute: 1,
        ..Default::default()
    })
    .await;
    let alice = Identity::generate("Alice");
    let bob = Identity::generate("Bob");
    register(&state, &alice).await;
    let request = message(&alice, &bob, FIRST, 1, 60);
    let mut forged = request.clone();
    forged.signature.clear();
    assert!(matches!(
        send(&state, forged).await,
        Err(AppError::BadRequest(_))
    ));
    send(&state, request.clone()).await.unwrap();
    assert!(matches!(
        send(&state, request).await,
        Err(AppError::TooManyRequests(_))
    ));
}

#[tokio::test]
async fn mailbox_retry_binds_content_recipient_and_original_deadline() {
    let state = state(AntiAbuseLimits::default()).await;
    let alice = Identity::generate("Alice");
    let bob = Identity::generate("Bob");
    register(&state, &alice).await;
    let first = send(&state, message(&alice, &bob, FIRST, 1, 60))
        .await
        .unwrap();
    let retry = send(&state, message(&alice, &bob, FIRST, 1, 600))
        .await
        .unwrap();
    assert_eq!(first.stored_until_unix_ms, retry.stored_until_unix_ms);
    let carol = Identity::generate("Carol");
    assert!(matches!(
        send(&state, message(&alice, &carol, FIRST, 1, 60)).await,
        Err(AppError::Conflict(_))
    ));
    sqlx::query("UPDATE mailbox_envelopes SET envelope_sha256=NULL")
        .execute(&state.pool)
        .await
        .unwrap();
    assert!(matches!(
        send(&state, message(&alice, &bob, FIRST, 2, 60)).await,
        Err(AppError::Conflict(_))
    ));
    sqlx::query("UPDATE mailbox_envelopes SET expires_at_unix_ms=1")
        .execute(&state.pool)
        .await
        .unwrap();
    send(&state, message(&alice, &bob, FIRST, 2, 60))
        .await
        .unwrap();
    let bytes: Vec<u8> = sqlx::query_scalar("SELECT envelope_bytes FROM mailbox_envelopes")
        .fetch_one(&state.pool)
        .await
        .unwrap();
    assert_eq!(bytes, vec![2; 64]);
}

#[tokio::test]
async fn concurrent_admission_respects_count_and_reuses_capacity_after_ack() {
    let state = state(AntiAbuseLimits {
        max_mailbox_envelopes: 1,
        ..Default::default()
    })
    .await;
    let alice = Identity::generate("Alice");
    let bob = Identity::generate("Bob");
    register(&state, &alice).await;
    register(&state, &bob).await;
    let (a, b) = tokio::join!(
        send(&state, message(&alice, &bob, FIRST, 1, 60)),
        send(&state, message(&alice, &bob, SECOND, 2, 60))
    );
    let (winner, loser) = match (a, b) {
        (Ok(_), Err(AppError::TooManyRequests(_))) => (FIRST, SECOND),
        (Err(AppError::TooManyRequests(_)), Ok(_)) => (SECOND, FIRST),
        other => panic!("unexpected concurrent result: {other:?}"),
    };
    let ack = MailboxAckRequest::create(&bob, vec![winner.into()], now_unix_ms().unwrap()).unwrap();
    let deleted = ack_mailbox(
        State(state.clone()),
        Path(bob.public.key_id.clone()),
        Json(ack),
    )
    .await
    .unwrap();
    assert_eq!(deleted.deleted_count, 1);
    send(&state, message(&alice, &bob, loser, 3, 60))
        .await
        .unwrap();
}

#[tokio::test]
async fn synced_mail_uses_global_capacity_atomically_and_paginates_by_bytes() {
    let mut state = state(AntiAbuseLimits {
        max_envelope_bytes: 100,
        max_global_mailbox_bytes: 100,
        ..Default::default()
    })
    .await;
    let now = now_unix_ms().unwrap();
    let mut request = sync_request(now);
    let alice = Identity::generate("Alice");
    let bob = Identity::generate("Bob");
    register(&state, &bob).await;
    for id in [FIRST, SECOND] {
        let message = message(&alice, &bob, id, 1, 60);
        request.mailbox_envelopes.push(NodeSyncMailboxEnvelope {
            recipient_key_id: message.recipient_key_id,
            sender_key_id: message.sender_key_id,
            envelope_id: message.envelope_id,
            envelope_b64: message.envelope_b64,
            envelope_sha256: Some(message.envelope_sha256),
            received_at_unix_ms: now,
            expires_at_unix_ms: now + 60_000,
        });
    }
    assert!(matches!(
        apply_node_sync_push(&state, &request, now).await,
        Err(AppError::TooManyRequests(_))
    ));
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT COUNT(*) FROM mailbox_envelopes")
            .fetch_one(&state.pool)
            .await
            .unwrap(),
        0
    );
    state.limits.max_global_mailbox_bytes = 128;
    request.mailbox_envelopes[1].envelope_sha256 = Some("wrong".into());
    assert!(matches!(
        apply_node_sync_push(&state, &request, now).await,
        Err(AppError::BadRequest(_))
    ));
    request.mailbox_envelopes[1].envelope_sha256 = None;
    assert_eq!(
        apply_node_sync_push(&state, &request, now)
            .await
            .unwrap()
            .mailbox_envelopes,
        2
    );
    assert_eq!(
        apply_node_sync_push(&state, &request, now)
            .await
            .unwrap()
            .mailbox_envelopes,
        0
    );
    let page = load_node_sync_snapshot(&state, now, 100, &NodeSyncCursor::default())
        .await
        .unwrap();
    assert_eq!(page.mailbox_envelopes.len(), 1);
    assert_eq!(page.mailbox_envelopes[0].envelope_id, FIRST);
    let next = load_node_sync_snapshot(&state, now, 100, &page.next_cursor)
        .await
        .unwrap();
    assert_eq!(next.mailbox_envelopes.len(), 1);
    assert_eq!(next.mailbox_envelopes[0].envelope_id, SECOND);
    let pull = MailboxPullRequest::create(&bob, Some(50), now).unwrap();
    let response = pull_mailbox(State(state), Path(bob.public.key_id), Json(pull))
        .await
        .unwrap();
    assert_eq!(response.envelopes.len(), 1);
    assert_eq!(response.envelopes[0].envelope_id, FIRST);
}

#[tokio::test]
async fn synced_receipt_prevents_redelivery_before_tombstone_page_arrives() {
    let state = state(AntiAbuseLimits::default()).await;
    let alice = Identity::generate("Alice");
    let bob = Identity::generate("Bob");
    register(&state, &alice).await;
    let submitted = message(&alice, &bob, FIRST, 1, 60);
    send(&state, submitted.clone()).await.unwrap();
    let now = now_unix_ms().unwrap();
    let mut request = sync_request(now);
    request.delivery_receipts.push(NodeSyncDeliveryReceipt {
        sender_key_id: "another-sender".into(),
        recipient_key_id: bob.public.key_id,
        envelope_id: FIRST.into(),
        delivered_at_unix_ms: now,
        expires_at_unix_ms: now + 60_000,
    });
    assert!(matches!(
        apply_node_sync_push(&state, &request, now).await,
        Err(AppError::Conflict(_))
    ));
    request.delivery_receipts[0].sender_key_id = alice.public.key_id;
    request.delivery_receipts[0].delivered_at_unix_ms = now + 60_000;
    assert!(matches!(
        apply_node_sync_push(&state, &request, now).await,
        Err(AppError::BadRequest(_))
    ));
    request.delivery_receipts[0].delivered_at_unix_ms = now;
    let applied = apply_node_sync_push(&state, &request, now).await.unwrap();
    assert_eq!(applied.mailbox_deleted_by_tombstone, 1);
    send(&state, submitted).await.unwrap();
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT COUNT(*) FROM mailbox_envelopes")
            .fetch_one(&state.pool)
            .await
            .unwrap(),
        0
    );
}

#[tokio::test]
async fn relay_replay_cannot_change_recipient_between_ack_and_receipt_pages() {
    let state = state(AntiAbuseLimits::default()).await;
    let alice = Identity::generate("Alice");
    let bob = Identity::generate("Bob");
    let carol = Identity::generate("Carol");
    register(&state, &alice).await;
    let now = now_unix_ms().unwrap();
    let mut page = sync_request(now);
    page.mailbox_ack_tombstones.push(NodeSyncMailboxAckTombstone {
        sender_key_id: Some(alice.public.key_id.clone()),
        recipient_key_id: bob.public.key_id.clone(),
        envelope_id: FIRST.into(),
        acked_at_unix_ms: now,
        expires_at_unix_ms: now + 60_000,
    });
    apply_node_sync_push(&state, &page, now).await.unwrap();
    assert!(matches!(
        send(&state, message(&alice, &carol, FIRST, 1, 60)).await,
        Err(AppError::Conflict(_))
    ));
    send(&state, message(&alice, &bob, FIRST, 1, 60)).await.unwrap();
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT COUNT(*) FROM mailbox_envelopes")
            .fetch_one(&state.pool).await.unwrap(),
        0
    );
    send(&state, message(&alice, &carol, SECOND, 1, 60)).await.unwrap();
}

#[tokio::test]
async fn relay_replay_shorter_peer_receipt_cannot_reopen_a_delivered_message() {
    let state = state(AntiAbuseLimits::default()).await;
    let alice = Identity::generate("Alice");
    let bob = Identity::generate("Bob");
    let now = now_unix_ms().unwrap();
    let mut page = sync_request(now);
    page.delivery_receipts.push(NodeSyncDeliveryReceipt {
        sender_key_id: alice.public.key_id.clone(),
        recipient_key_id: bob.public.key_id.clone(),
        envelope_id: FIRST.into(),
        delivered_at_unix_ms: now,
        expires_at_unix_ms: now + 60_000,
    });
    apply_node_sync_push(&state, &page, now).await.unwrap();
    page.delivery_receipts[0].delivered_at_unix_ms = now + 10;
    page.delivery_receipts[0].expires_at_unix_ms = now + 1_000;
    apply_node_sync_push(&state, &page, now + 10).await.unwrap();
    // Advance only the explicit fixture time. Replay a still-valid peer page
    // after the shorter peer's deadline, before the original ACK expires.
    cleanup_expired(&state.pool, now + 2_000).await.unwrap();
    let mut retry = sync_request(now + 2_000);
    retry.mailbox_envelopes.push(NodeSyncMailboxEnvelope {
        sender_key_id: alice.public.key_id,
        recipient_key_id: bob.public.key_id,
        envelope_id: FIRST.into(),
        envelope_sha256: None,
        envelope_b64: envelope_core::encode_bytes(&[1; 64]),
        received_at_unix_ms: now - 1,
        expires_at_unix_ms: now + 30_000,
    });
    let result = apply_node_sync_push(&state, &retry, now + 2_000).await.unwrap();
    assert_eq!(result.mailbox_envelopes, 0, "delivered envelope was resurrected");
    let deadline = sqlx::query_scalar::<_, i64>("SELECT expires_at_unix_ms FROM delivery_receipts")
        .fetch_one(&state.pool).await.unwrap();
    assert_eq!(from_i64_ms(deadline), now + 60_000);
}

#[tokio::test]
async fn synced_route_requires_signed_fields_and_cannot_rollback_generation() {
    let state = state(AntiAbuseLimits::default()).await;
    let alice = Identity::generate("Alice");
    let old = registration(&alice, 1);
    let current = registration(&alice, 2);
    let _ = register_device(State(state.clone()), Json(current.clone()))
        .await
        .unwrap();
    assert!(matches!(
        register_device(State(state.clone()), Json(old.clone())).await,
        Err(AppError::Conflict(_))
    ));
    let now = now_unix_ms().unwrap();
    let mut request = sync_request(now);
    request.device_routes.push(NodeSyncDeviceRoute {
        owner_key_id: alice.public.key_id.clone(),
        device_id: "wrong".into(),
        owner_contact_json: serde_json::to_string(&old.owner_contact).unwrap(),
        endpoint_json: serde_json::to_string(&old.endpoint).unwrap(),
        expires_at_unix_ms: old.endpoint.expires_at_unix_ms,
        updated_at_unix_ms: now,
    });
    assert!(matches!(
        apply_node_sync_push(&state, &request, now).await,
        Err(AppError::BadRequest(_))
    ));
    request.device_routes[0].device_id = old.endpoint.device_id.clone();
    assert_eq!(
        apply_node_sync_push(&state, &request, now)
            .await
            .unwrap()
            .device_routes,
        0
    );
    let route = lookup_route(
        State(state),
        Path((alice.public.key_id, old.endpoint.device_id)),
    )
    .await
    .unwrap();
    assert_eq!(
        route.0.endpoint.unwrap().signature,
        current.endpoint.signature
    );
}

#[tokio::test]
async fn intro_retries_keep_first_owner_and_answer() {
    let state = state(AntiAbuseLimits::default()).await;
    let bundle = |name| {
        envelope_core::create_intro_bundle(&Identity::generate(name), "phone", None, vec![], 60)
            .unwrap()
    };
    let alice = bundle("Alice");
    let bob = bundle("Bob");
    let publish = |owner_bundle| {
        publish_intro_session(
            State(state.clone()),
            Path("session".into()),
            Json(IntroSessionPublishRequest {
                version: SERVER_PROTOCOL_VERSION,
                owner_bundle,
            }),
        )
    };
    let answer = |responder_bundle| {
        respond_intro_session(
            State(state.clone()),
            Path("session".into()),
            Json(IntroSessionRespondRequest {
                version: SERVER_PROTOCOL_VERSION,
                responder_bundle,
            }),
        )
    };
    let _ = publish(alice.clone()).await.unwrap();
    let _ = answer(bob.clone()).await.unwrap();
    let _ = publish(alice.clone()).await.unwrap();
    let _ = answer(bob.clone()).await.unwrap();
    assert!(matches!(
        publish(bundle("Mallory")).await,
        Err(AppError::Conflict(_))
    ));
    assert!(matches!(
        answer(bundle("Carol")).await,
        Err(AppError::Conflict(_))
    ));
    let reply = poll_intro_session(State(state), Path("session".into()))
        .await
        .unwrap();
    assert_eq!(reply.owner_key_id, alice.contact.key_id);
    assert_eq!(
        reply.0.responder_bundle.unwrap().contact.key_id,
        bob.contact.key_id
    );
}

#[tokio::test]
async fn legacy_migration_refuses_ha_database_before_creating_any_legacy_table() {
    let pool = SqlitePoolOptions::new()
        .max_connections(1)
        .connect("sqlite::memory:")
        .await
        .unwrap();
    sqlx::query("CREATE TABLE ha_meta(singleton INTEGER)")
        .execute(&pool)
        .await
        .unwrap();
    assert!(migrate(&pool).await.is_err());
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT COUNT(*) FROM sqlite_master WHERE type='table'")
            .fetch_one(&pool)
            .await
            .unwrap(),
        1
    );
}
