//! Account membership is independent of the device roster. Only authenticated
//! envelopes supply the actor. Replay the control log for imports as well as live use.
use anyhow::{Result, bail, ensure};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
struct Action {
    group: String,
    actor: String,
    id: String,
    kind: String,
    epoch: u64,
    time: u64,
    #[serde(default)]
    value: String,
    #[serde(default)]
    policy: String,
    #[serde(default)]
    users: Vec<String>,
}
#[derive(Serialize, Default)]
struct State {
    group: String,
    name: String,
    avatar: String,
    policy: String,
    owner: String,
    epoch: u64,
    created: u64,
    updated: u64,
    active: bool,
    members: BTreeMap<String, String>,
    votes: BTreeMap<String, BTreeSet<String>>,
    initial: BTreeSet<String>,
}
fn key(s: &str) -> bool {
    s.len() == 32
        && s.bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
}
impl State {
    fn current(&self) -> BTreeSet<String> {
        self.members
            .iter()
            .filter(|(_, v)| matches!(v.as_str(), "pending" | "accepted" | "active"))
            .map(|(k, _)| k.clone())
            .collect()
    }
    fn active_keys(&self) -> BTreeSet<String> {
        self.members
            .iter()
            .filter(|(_, v)| *v == "active")
            .map(|(k, _)| k.clone())
            .collect()
    }
    fn apply(&mut self, a: &Action) -> Result<BTreeSet<String>> {
        let who = &a.actor;
        let v = &a.value;
        ensure!(
            key(who)
                && key(&a.id)
                && key(a.group.strip_prefix("grp-").unwrap_or(""))
                && a.time > 0
                && a.time <= super::MAX_SAFE_JSON_INTEGER,
            "invalid group action"
        );
        ensure!(
            a.epoch == self.epoch && v.len() <= 4096 && a.users.len() <= 256,
            "stale group epoch or invalid limits"
        );
        let mut targets = self.current();
        let old = self.active_keys();
        let owner = who == &self.owner;
        if self.epoch == 0 {
            ensure!(
                a.kind == "create"
                    && matches!(a.policy.as_str(), "normal" | "verified" | "consensus")
                    && a.users.len() >= 2
                    && !v.trim().is_empty(),
                "invalid group creation"
            );
            self.owner = who.clone();
            self.policy = a.policy.clone();
            self.group = a.group.clone();
            self.name = v.clone();
            self.avatar = v.clone();
            self.active = true;
            self.created = a.time;
            self.members.insert(who.clone(), "active".into());
            self.initial.extend(a.users.iter().cloned());
        } else {
            ensure!(
                self.active && self.group == a.group && targets.contains(who),
                "inactive group or actor"
            );
        }
        match a.kind.as_str() {
            "create" | "invite" => {
                ensure!(
                    (a.kind == "create" && self.epoch == 0)
                        || (a.kind == "invite" && owner && !a.users.is_empty()),
                    "only owner can invite"
                );
                for k in &a.users {
                    ensure!(
                        key(k) && !self.members.contains_key(k),
                        "invalid or duplicate invite"
                    );
                    self.members.insert(k.clone(), "pending".into());
                    self.votes.insert(k.clone(), BTreeSet::from([who.clone()]));
                }
                ensure!(self.members.len() <= 256, "group membership limit");
            }
            "accept" => {
                ensure!(self.members[who] == "pending", "no pending invitation");
                let status = if self.policy == "consensus" && !self.initial.contains(who) {
                    "accepted"
                } else {
                    "active"
                };
                self.members.insert(who.clone(), status.into());
            }
            "endorse" => {
                ensure!(
                    self.policy == "consensus"
                        && old.contains(who)
                        && who != v
                        && self
                            .members
                            .get(v)
                            .is_some_and(|s| s == "accepted" || s == "pending"),
                    "invalid endorsement"
                );
                ensure!(
                    self.votes.entry(v.clone()).or_default().insert(who.clone()),
                    "duplicate endorsement"
                );
            }
            "leave" | "remove" => {
                let k = if a.kind == "leave" {
                    who
                } else {
                    ensure!(
                        owner && who != v && targets.contains(v),
                        "owner required for removal"
                    );
                    v
                };
                self.members.insert(
                    k.clone(),
                    if a.kind == "leave" { "left" } else { "removed" }.into(),
                );
                self.active = self.current().len() >= 3 && self.members[&self.owner] == "active";
            }
            "rename" | "avatar" => {
                ensure!(owner && !v.trim().is_empty(), "owner required for metadata");
                if a.kind == "rename" {
                    self.name = v.clone()
                } else {
                    self.avatar = v.clone()
                }
            }
            "message" => {
                ensure!(old.contains(who), "inactive sender");
                let mut recipients = old;
                recipients.remove(who);
                if self.policy == "verified" {
                    recipients.retain(|k| a.users.contains(k));
                }
                ensure!(!recipients.is_empty(), "no eligible group recipients");
                return Ok(recipients);
            }
            _ => bail!("unsupported group action"),
        }
        if self.active && self.policy == "consensus" {
            let eligible = self.active_keys();
            let threshold = (eligible.len() * 3).div_ceil(5);
            for (k, s) in &mut self.members {
                if s == "accepted" && self.votes[k].intersection(&eligible).count() >= threshold {
                    *s = "active".into();
                }
            }
        }
        self.epoch += 1;
        self.updated = self.updated.max(a.time);
        targets.extend(self.current());
        targets.remove(who);
        Ok(targets)
    }
}
pub(super) fn step(
    me: &str,
    actor: &str,
    mut log: Vec<Value>,
    action: Option<Value>,
) -> Result<Value> {
    ensure!(key(me), "invalid local account");
    let mut state = State::default();
    let mut seen = BTreeSet::new();
    for item in &log {
        let a: Action = serde_json::from_value(item.clone())?;
        ensure!(
            a.kind != "message" && seen.insert(a.id.clone()),
            "invalid group history"
        );
        state.apply(&a)?;
    }
    let mut targets = BTreeSet::new();
    if let Some(raw) = action {
        let a: Action = serde_json::from_value(raw.clone())?;
        ensure!(
            a.actor == actor && !seen.contains(&a.id),
            "group actor or id mismatch"
        );
        targets = state.apply(&a)?;
        ensure!(actor == me || targets.contains(me), "not in group audience");
        if a.kind != "message" {
            log.push(raw)
        }
    }
    ensure!(
        state.members.contains_key(me),
        "group not addressed to account"
    );
    Ok(json!({"state":state,"log":log,"targets":targets}))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn policies_and_removal() {
        let ids: Vec<_> = (1..=5).map(|i| format!("{i:032x}")).collect();
        let run = |log: &Vec<Value>,
                   who: usize,
                   kind: &str,
                   value: &str,
                   users: &[String],
                   policy: &str| {
            let n = log.len();
            step(
                &ids[who],
                &ids[who],
                log.clone(),
                Some(
                    json!({"actor":ids[who],"id":format!("{n:032x}"),"group":format!("grp-{}",ids[0]),"kind":kind,"value":value,"users":users,"policy":policy,"epoch":n,"time":1}),
                ),
            )
        };
        for policy in ["normal", "verified", "consensus"] {
            let mut log = vec![];
            let take = |v: Value| v["log"].as_array().unwrap().clone();
            log = take(run(&log, 0, "create", "g", &ids[1..3], policy).unwrap());
            assert!(run(&log, 1, "message", "", &ids, policy).is_err());
            for i in 1..3 {
                log = take(run(&log, i, "accept", "", &[], policy).unwrap())
            }
            assert_eq!(
                run(&log, 1, "message", "", &[], policy).is_err(),
                policy == "verified"
            );
            assert!(run(&log, 1, "rename", "evil", &[], policy).is_err());
            log = take(run(&log, 0, "invite", "", &ids[3..4], policy).unwrap());
            log = take(run(&log, 3, "accept", "", &[], policy).unwrap());
            if policy == "consensus" {
                assert!(run(&log, 3, "message", "", &ids, policy).is_err());
                assert!(run(&log, 0, "endorse", &ids[3], &[], policy).is_err());
                log = take(run(&log, 1, "endorse", &ids[3], &[], policy).unwrap());
            }
            assert!(run(&log, 3, "message", "", &ids, policy).is_ok());
            log = take(run(&log, 0, "remove", &ids[3], &[], policy).unwrap());
            assert!(run(&log, 3, "message", "", &ids, policy).is_err());
            log = take(run(&log, 0, "leave", "", &[], policy).unwrap());
            assert!(run(&log, 1, "message", "", &ids, policy).is_err());
        }
    }
}
