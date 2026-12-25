//! Business replication is independent of the three control voters. A decision
//! still requires a durable local prepare and exactly one distinct peer proof.
//! A bad or slow origin must not mask the remaining signed members.
use super::{Coordinator, PreparedOperation, digest};
use crate::storage::v2::MAX_PREPARED_BYTES;
use anyhow::{Context, Result, ensure};
use envelope_server_core::ha::{ClusterConfigV2, DecimalU64, PrepareAck, ServiceMode};
use serde::Deserialize;
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    future::Future,
    sync::atomic::{AtomicUsize, Ordering},
    task::Poll,
    time::Duration,
};

pub(super) fn legacy_peer(
    cluster: &ClusterConfigV2,
    local: &str,
    url: String,
) -> Result<BTreeMap<String, String>> {
    ensure!(
        cluster.business_nodes.len() == 2,
        "configurations above two business nodes require peer_urls"
    );
    let peer = cluster
        .business_nodes
        .iter()
        .find(|n| n.node_id != local)
        .context("peer missing")?;
    Ok(BTreeMap::from([(peer.node_id.clone(), url)]))
}

pub(super) fn check_members(
    config: &ClusterConfigV2,
    local: &str,
    peers: &BTreeMap<String, String>,
) -> Result<()> {
    config.node(local)?;
    ensure!(
        !peers.is_empty()
            && peers.len() + 1 == config.business_nodes.len()
            && peers
                .keys()
                .all(|id| id != local && config.node(id).is_ok()),
        "peer_urls must name every other business node exactly once"
    );
    Ok(())
}

pub(crate) fn configured_peers(
    config: &ClusterConfigV2,
    local: &str,
    legacy: Option<String>,
    explicit: Option<BTreeMap<String, String>>,
    loopback: bool,
) -> Result<BTreeMap<String, String>> {
    let mut peers = match (legacy, explicit) {
        (Some(url), None) => legacy_peer(config, local, url)?,
        (None, Some(peers)) => peers,
        _ => anyhow::bail!("provide exactly one of peer_url or peer_urls"),
    };
    check_members(config, local, &peers)?;
    let mut seen = BTreeSet::new();
    for raw in peers.values_mut() {
        let url = reqwest::Url::parse(raw)?;
        ensure!(
            url.host().is_some()
                && url.username().is_empty()
                && url.password().is_none()
                && url.query().is_none()
                && url.fragment().is_none()
                && url.path() == "/"
                && url.port() != Some(0),
            "peer endpoint must be a bare origin"
        );
        if loopback {
            ensure!(
                url.scheme() == "http"
                    && url.host_str().is_some_and(|host| host
                        .trim_matches(['[', ']'])
                        .parse::<std::net::IpAddr>()
                        .is_ok_and(|ip| ip.is_loopback())),
                "development peer must be loopback"
            );
        } else {
            ensure!(url.scheme() == "https", "replica peer must use mTLS");
        }
        *raw = url.origin().ascii_serialization();
        ensure!(seen.insert(raw.clone()), "duplicate replica origin");
    }
    Ok(peers)
}

// Keep at most three requests alive, even when the signed roster is long.
// Retain working routes for slow transfers. Rotate a probe through the other
// origins so a group of black holes cannot mask a healthy later member.
const MAX_IN_FLIGHT: usize = 3;
const HEALTH_BUDGET: Duration = Duration::from_secs(3);
const TRANSFER_BUDGET: Duration = Duration::from_secs(60);

pub(super) struct PeerSet {
    origins: Vec<(String, String)>,
    preferred: AtomicUsize,
    cursor: AtomicUsize,
}

impl From<BTreeMap<String, String>> for PeerSet {
    fn from(peers: BTreeMap<String, String>) -> Self {
        Self {
            origins: peers.into_iter().collect(),
            preferred: AtomicUsize::new(usize::MAX),
            cursor: AtomicUsize::new(0),
        }
    }
}

impl PeerSet {
    fn order(&self, holders: &[PrepareAck]) -> VecDeque<usize> {
        let count = self.origins.len();
        let mut indices = VecDeque::with_capacity(count);
        // Historical acknowledgements hint at likely copies. Never derive a
        // destination from an archived configuration or a removed identity.
        for ack in holders {
            if let Ok(index) = self
                .origins
                .binary_search_by(|(id, _)| id.cmp(&ack.node_id))
                && !indices.contains(&index)
            {
                indices.push_back(index);
            }
        }
        let preferred = self.preferred.load(Ordering::Relaxed);
        if preferred < count && !indices.contains(&preferred) {
            indices.push_back(preferred);
        }
        let priority = indices.len();
        let start = self.cursor.fetch_add(1, Ordering::Relaxed) % count;
        for offset in 0..count {
            let i = (start + offset) % count;
            if !indices.iter().take(priority).any(|&prior| prior == i) {
                indices.push_back(i);
            }
        }
        indices
    }
}

async fn first_valid<'a, T, F>(
    peers: &'a PeerSet,
    holders: &[PrepareAck],
    budget: Duration,
    request: impl Fn(&'a str, &'a str) -> F,
) -> Result<T>
where
    F: Future<Output = Result<T>>,
{
    ensure!(!peers.origins.is_empty(), "peer missing");
    let deadline = tokio::time::Instant::now() + budget;
    let mut untried = peers.order(holders);
    let mut deferred = VecDeque::new();
    let mut active = Vec::with_capacity(MAX_IN_FLIGHT);
    let mut last_error = None;
    let probe_delay = Duration::from_millis(250).min(budget / (2 * peers.origins.len() as u32));
    loop {
        while active.len() < MAX_IN_FLIGHT {
            let Some(index) = untried.pop_front().or_else(|| deferred.pop_front()) else {
                break;
            };
            let (id, origin) = &peers.origins[index];
            active.push((index, Box::pin(request(id, origin))));
        }
        if active.is_empty() {
            return Err(last_error.context("all replica routes failed")?);
        }
        let remaining = deadline.saturating_duration_since(tokio::time::Instant::now());
        ensure!(!remaining.is_zero(), "replica request deadline exceeded");
        let probe = if !untried.is_empty() {
            probe_delay
        } else {
            // The second pass lets preempted slow peers finish within a fair
            // share of the remaining deadline. Never retry a rejected proof.
            remaining / (deferred.len() as u32 + 1)
        };
        // The futures borrow the operation and coordinator. Dropping the
        // race cancels all unfinished HTTP calls without spawning any tasks.
        let completed = std::future::poll_fn(|cx| {
            for (i, (_, future)) in active.iter_mut().enumerate() {
                if let Poll::Ready(result) = future.as_mut().poll(cx) {
                    return Poll::Ready((i, result));
                }
            }
            Poll::Pending
        });
        match tokio::time::timeout(probe.min(remaining), completed).await {
            Ok((slot, result)) => {
                let (index, _) = active.remove(slot);
                match result {
                    Ok(value) => {
                        peers.preferred.store(index, Ordering::Relaxed);
                        return Ok(value);
                    }
                    Err(error) => last_error = Some(error),
                }
            }
            Err(_) => {
                let (index, _) = active.pop().context("missing replica probe")?;
                if !untried.is_empty() {
                    deferred.push_back(index);
                }
            }
        }
    }
}

async fn read_bounded(mut response: reqwest::Response, limit: usize) -> Result<Vec<u8>> {
    ensure!(
        response.status().is_success(),
        "peer HTTP error {}",
        response.status()
    );
    ensure!(
        response.content_length().unwrap_or(0) <= limit as u64,
        "oversized peer response"
    );
    let mut bytes = Vec::new();
    while let Some(part) = response.chunk().await? {
        ensure!(part.len() <= limit - bytes.len(), "oversized peer response");
        bytes.extend_from_slice(&part);
    }
    Ok(bytes)
}

fn matches_replica_config(health: &serde_json::Value, config: &ClusterConfigV2) -> bool {
    health["cluster_id"] == config.cluster_id
        && DecimalU64::deserialize(&health["config_epoch"]).ok() == Some(config.config_epoch)
        && DecimalU64::deserialize(&health["control_generation"]).ok()
            == Some(config.control_generation)
}

impl Coordinator {
    pub(super) async fn replica_mode(&self) -> ServiceMode {
        let available = first_valid(
            &self.peer_urls,
            &[],
            HEALTH_BUDGET,
            |id, origin| async move {
                let response = self
                    .peer
                    .get(format!("{origin}/internal/v2/health"))
                    .timeout(Duration::from_secs(3))
                    .send()
                    .await?;
                let health: serde_json::Value =
                    serde_json::from_slice(&read_bounded(response, 16_384).await?)?;
                let member = self.config.node(id)?;
                ensure!(
                    health["node_id"] == id
                        && health["node_incarnation"] == member.node_incarnation,
                    "unexpected peer identity"
                );
                if self.peer_urls.origins.len() > 1 || health.get("config_epoch").is_some() {
                    ensure!(
                        matches_replica_config(&health, &self.config),
                        "unexpected replica configuration"
                    );
                }
                Ok(())
            },
        )
        .await;
        if available.is_ok() {
            ServiceMode::Normal
        } else {
            ServiceMode::Degraded
        }
    }

    pub(super) async fn fetch_payload(
        &self,
        hash: &str,
        holders: &[PrepareAck],
    ) -> Result<PreparedOperation> {
        first_valid(
            &self.peer_urls,
            holders,
            TRANSFER_BUDGET,
            |id, origin| async move {
                let response = self
                    .peer
                    .get(format!("{origin}/internal/v2/payload/{hash}"))
                    .send()
                    .await?;
                let mut identities = response.headers().get_all("x-envelope-node").iter();
                let source = identities.next();
                if self.peer_urls.origins.len() > 1 || source.is_some() {
                    ensure!(
                        source.is_some_and(|v| v == id) && identities.next().is_none(),
                        "unexpected payload source"
                    );
                }
                let bytes = read_bounded(response, MAX_PREPARED_BYTES).await?;
                ensure!(digest(&bytes) == hash, "peer payload hash mismatch");
                let operation: PreparedOperation = serde_json::from_slice(&bytes)?;
                ensure!(operation.encoded()? == bytes, "noncanonical peer payload");
                Ok(operation)
            },
        )
        .await
        .context("PAYLOAD_UNAVAILABLE")
    }

    pub(super) async fn replicate(
        &self,
        op: &PreparedOperation,
        hash: &str,
        term: u64,
    ) -> Result<PrepareAck> {
        ensure!(
            op.leader_term == term,
            "NOT_LEADER: mismatched preparation term"
        );
        let body = axum::body::Bytes::from(op.encoded()?);
        first_valid(&self.peer_urls, &[], TRANSFER_BUDGET, |id, origin| {
            let body = body.clone();
            async move {
                let response = self
                    .peer
                    .post(format!("{origin}/internal/v2/prepare"))
                    .header("content-type", "application/json")
                    .body(body)
                    .send()
                    .await?;
                let ack: PrepareAck =
                    serde_json::from_slice(&read_bounded(response, 16_384).await?)?;
                ack.verify(&self.config)?;
                ensure!(
                    ack.node_id == id
                        && ack.node_id != self.node_id
                        && ack.attempt_id == op.attempt_id
                        && ack.payload_hash == hash
                        && ack.logical_hash == op.logical_hash
                        && ack.operation_id == op.operation_id
                        && ack.actor_id == op.actor_id
                        && ack.leader_term.0 == term,
                    "peer preparation proof mismatch"
                );
                Ok(ack)
            }
        })
        .await
        .map_err(|_| anyhow::anyhow!("REPLICA_UNAVAILABLE: no valid durable replica proof"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use envelope_server_core::ha::BusinessNode;

    #[test]
    fn replica_health_requires_matching_canonical_decimal_strings() {
        use serde_json::json;
        let config = cluster();
        let valid = json!({
            "cluster_id": config.cluster_id,
            "config_epoch": config.config_epoch,
            "control_generation": config.control_generation
        });
        assert!(matches_replica_config(&valid, &config));
        for (field, invalid) in [
            ("cluster_id", json!("other")),
            ("config_epoch", json!("03")),
            ("config_epoch", json!("4")),
            ("config_epoch", json!(3)),
            ("control_generation", json!(1)),
            ("control_generation", json!("2")),
            ("control_generation", json!(null)),
        ] {
            let mut health = valid.clone();
            health[field] = invalid;
            assert!(!matches_replica_config(&health, &config));
        }
    }

    fn cluster() -> ClusterConfigV2 {
        ClusterConfigV2 {
            protocol_version: 2,
            cluster_id: "configuration-test".into(),
            control_generation: 1.into(),
            config_epoch: 3.into(),
            business_nodes: ["s1", "s2", "s3"]
                .map(|id| BusinessNode {
                    node_id: id.into(),
                    public_url: format!("https://{id}.example.test"),
                    node_incarnation: format!("{id}-1"),
                    signing_public: envelope_core::Identity::generate(id).public.signing_public,
                })
                .to_vec(),
            control_node_ids: vec!["q".into(), "s1".into(), "s2".into()],
            issued_at: 1.into(),
            not_after: 2.into(),
            signature: String::new(),
        }
    }

    #[test]
    fn require_unambiguous_authenticated_origins() -> Result<()> {
        let mut config = cluster();
        let one = "https://127.0.0.1:19445";
        let two = "https://127.0.0.1:19446/";
        let map = |id: &str, url: &str| {
            BTreeMap::from([("s2".into(), one.into()), (id.into(), url.into())])
        };
        let peers = configured_peers(&config, "s1", None, Some(map("s3", two)), false)?;
        assert_eq!(peers["s3"], "https://127.0.0.1:19446");
        for origin in [
            one,
            "https://127.0.0.1:19445/",
            "http://127.0.0.1:19446",
            "https://example.test/foo",
            "https://user@example.test",
            "https://example.test?test",
        ] {
            assert!(configured_peers(&config, "s1", None, Some(map("s3", origin)), false).is_err());
        }
        for id in ["s1", "s2", "q", "other"] {
            assert!(configured_peers(&config, "s1", None, Some(map(id, two)), false).is_err());
        }
        assert!(
            configured_peers(&config, "s1", Some(one.into()), Some(map("s3", two)), false).is_err()
        );
        assert!(configured_peers(&config, "s1", Some(one.into()), None, false).is_err());
        config.business_nodes.pop();
        assert_eq!(
            configured_peers(&config, "s1", Some(one.into()), None, false)?["s2"],
            one
        );
        assert!(
            configured_peers(
                &config,
                "s1",
                Some("http://example.test".into()),
                None,
                true
            )
            .is_err()
        );
        assert!(
            configured_peers(&config, "s1", Some("http://127.0.0.1:1".into()), None, true).is_ok()
        );
        Ok(())
    }

    #[tokio::test]
    async fn valid_peer_wins_over_fast_failure_or_unresponsive_peer() -> Result<()> {
        let peers = PeerSet::from(BTreeMap::from([
            ("s2".into(), "a".into()),
            ("s3".into(), "b".into()),
        ]));
        for good in ["s2", "s3"] {
            for stall in [true, false] {
                let call = first_valid(&peers, &[], HEALTH_BUDGET, |id, _| async move {
                    if id == good {
                        tokio::task::yield_now().await;
                        return Ok(id);
                    }
                    if stall {
                        std::future::pending::<()>().await;
                    }
                    anyhow::bail!("invalid peer proof")
                });
                assert_eq!(
                    tokio::time::timeout(Duration::from_secs(2), call).await??,
                    good
                );
            }
        }
        let failed: Result<()> = first_valid(&peers, &[], HEALTH_BUDGET, |_, _| async {
            anyhow::bail!("peer down")
        })
        .await;
        assert!(failed.is_err());
        Ok(())
    }

    #[tokio::test]
    async fn large_roster_caps_work_and_reaches_tail() -> Result<()> {
        let peers = PeerSet::from(
            (1..=16)
                .map(|i| (format!("s{i:02}"), format!("route-{i}")))
                .collect::<BTreeMap<_, _>>(),
        );
        let active = AtomicUsize::new(0);
        let peak = AtomicUsize::new(0);
        struct Running<'a>(&'a AtomicUsize);
        impl Drop for Running<'_> {
            fn drop(&mut self) {
                self.0.fetch_sub(1, Ordering::SeqCst);
            }
        }
        let id = first_valid(&peers, &[], HEALTH_BUDGET, |id, _| {
            let count = active.fetch_add(1, Ordering::SeqCst) + 1;
            let guard = Running(&active);
            peak.fetch_max(count, Ordering::SeqCst);
            async move {
                let _guard = guard;
                match id {
                    "s16" => Ok(id),
                    "s01" | "s02" | "s03" | "s04" => std::future::pending().await,
                    _ => anyhow::bail!("invalid or unavailable"),
                }
            }
        })
        .await?;
        assert_eq!(id, "s16");
        assert_eq!(peak.load(Ordering::SeqCst), MAX_IN_FLIGHT);
        assert_eq!(active.load(Ordering::SeqCst), 0);
        assert_eq!(peers.order(&[]).front().copied(), Some(15));
        Ok(())
    }
}
