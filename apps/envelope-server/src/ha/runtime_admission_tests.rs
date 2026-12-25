use super::*;

#[test]
fn permanent_input_errors_do_not_report_quorum_loss_and_capacity_indicates_backoff() {
    let invalid=envelope_server_core::ServerCoreError::InvalidField {
        field:"endpoint.p2p_ticket",detail:"missing ticket".into(),
    };
    let response=ApiError(invalid.into()).into_response();
    assert_eq!(response.status(),StatusCode::FORBIDDEN);
    let limited=ApiError(anyhow::anyhow!("RATE_LIMITED: mailbox capacity")).into_response();
    assert_eq!(limited.status(),StatusCode::TOO_MANY_REQUESTS);
    assert_eq!(limited.headers()["retry-after"],"1");
}

// Exercise the production admission middleware over HTTP while all business
// handlers remain in flight. No production node or etcd cluster is involved.
#[tokio::test]
async fn business_saturation_does_not_hide_cluster_discovery() {
    let entered=Arc::new(tokio::sync::Semaphore::new(0));
    let release=Arc::new(tokio::sync::Semaphore::new(0));
    let app=Router::new()
        .route("/v2/cluster/config",get(||async{"config"}))
        .route("/v2/cluster/status",get(||async{"status"}))
        .route("/v2/health",get(||async{"health"}))
        .route("/v2/envelopes",post({
            let entered=entered.clone();let release=release.clone();
            move || {let entered=entered.clone();let release=release.clone();async move {
                entered.add_permits(1);
                let _permit=release.acquire_owned().await.unwrap();
                "accepted"
            }}
        }))
        .layer(middleware::from_fn_with_state(PublicAdmission::new(PublicConcurrency::default()),admit_public));
    let listener=tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url=format!("http://{}",listener.local_addr().unwrap());
    let server=tokio::spawn(async move{axum::serve(listener,app).await.unwrap()});
    let client=reqwest::Client::builder().no_proxy().timeout(Duration::from_secs(5)).build().unwrap();
    let mut work=tokio::task::JoinSet::new();
    for _ in 0..16 {
        let client=client.clone();let url=url.clone();
        work.spawn(async move{client.post(format!("{url}/v2/envelopes")).send().await.unwrap()});
    }
    tokio::time::timeout(Duration::from_secs(5),entered.acquire_many(16)).await.unwrap().unwrap().forget();
    for path in ["cluster/config","cluster/status?nonce=independent-discovery","health"] {
        let response=client.get(format!("{url}/v2/{path}")).send().await.unwrap();
        assert_eq!(response.status(),StatusCode::OK,"business saturation hid {path}");
    }
    let busy=client.post(format!("{url}/v2/envelopes")).send().await.unwrap();
    assert_eq!(busy.status(),StatusCode::TOO_MANY_REQUESTS,"business capacity must remain bounded");
    assert_eq!(busy.headers()["retry-after"],"1");
    let error:Value=busy.json().await.unwrap();
    assert_eq!(error["reason"],"SERVER_BUSY");
    release.add_permits(16);
    while let Some(result)=work.join_next().await {assert_eq!(result.unwrap().status(),StatusCode::OK);}
    server.abort();
}

#[tokio::test]
async fn discovery_capacity_is_bounded_without_blocking_business() {
    let admission=PublicAdmission::new(PublicConcurrency::default());
    let held=admission.discovery.clone().acquire_many_owned(8).await.unwrap();
    let app=Router::new()
        .route("/v2/cluster/status",get(||async{"status"}))
        .route("/v2/envelopes",post(||async{"business"}))
        .layer(middleware::from_fn_with_state(admission,admit_public));
    let listener=tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url=format!("http://{}",listener.local_addr().unwrap());
    let server=tokio::spawn(async move{axum::serve(listener,app).await.unwrap()});
    let client=reqwest::Client::builder().no_proxy().timeout(Duration::from_secs(5)).build().unwrap();
    assert_eq!(client.get(format!("{url}/v2/cluster/status")).send().await.unwrap().status(),StatusCode::TOO_MANY_REQUESTS);
    assert_eq!(client.post(format!("{url}/v2/envelopes")).send().await.unwrap().status(),StatusCode::OK);
    drop(held);
    assert_eq!(client.get(format!("{url}/v2/cluster/status")).send().await.unwrap().status(),StatusCode::OK);
    server.abort();
}

#[test]
fn concurrency_configuration_defaults_and_validation() {
    let defaults:PublicConcurrency=serde_json::from_str("{}").unwrap();
    assert_eq!((defaults.business,defaults.discovery),(16,8));
    let custom:PublicConcurrency=serde_json::from_str(r#"{"business":24,"discovery":12}"#).unwrap();
    custom.validate().unwrap();
    let admission=PublicAdmission::new(custom);
    assert_eq!(admission.business.available_permits(),24);
    assert_eq!(admission.discovery.available_permits(),12);
    for invalid in [PublicConcurrency {business:0,discovery:8},PublicConcurrency {business:65,discovery:8},
        PublicConcurrency {business:16,discovery:0},PublicConcurrency {business:16,discovery:33}] {
        assert!(invalid.validate().is_err());
    }
    assert!(serde_json::from_str::<PublicConcurrency>(r#"{"busines":24}"#).is_err());
}

#[tokio::test]
async fn long_poll_saturation_does_not_block_mailbox_or_discovery() {
    let admission=PublicAdmission::new(PublicConcurrency {business:1,discovery:1});
    let waits=admission.waits.clone();
    let business=admission.business.clone();
    let app=Router::new()
        .route(WAIT_ROUTE,post(||async{"hint"}))
        .route("/v2/mailbox/{actor}/pull",post(||async{"mail"}))
        .route("/v2/cluster/status",get(||async{"status"}))
        .layer(middleware::from_fn_with_state(admission,admit_public));
    let listener=tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url=format!("http://{}",listener.local_addr().unwrap());
    let server=tokio::spawn(async move{axum::serve(listener,app).await.unwrap()});
    let client=reqwest::Client::builder().no_proxy().timeout(Duration::from_secs(5)).build().unwrap();
    let held=waits.acquire_many_owned(4).await.unwrap();
    let wait_url=format!("{url}/v2/mailbox/actor/wait");
    assert_eq!(client.post(&wait_url).send().await.unwrap().status(),StatusCode::TOO_MANY_REQUESTS);
    assert_eq!(client.post(format!("{url}/v2/mailbox/actor/pull")).send().await.unwrap().status(),StatusCode::OK);
    assert_eq!(client.get(format!("{url}/v2/cluster/status")).send().await.unwrap().status(),StatusCode::OK);
    drop(held);
    let _held=business.acquire_owned().await.unwrap();
    assert_eq!(client.post(&wait_url).send().await.unwrap().status(),StatusCode::OK);
    server.abort();
}
