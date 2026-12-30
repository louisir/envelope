//! Boundary fixtures use disposable identities and explicit logical times.
use anyhow::{Result, ensure};
use envelope_core::{Identity, multidevice::*};
use serde_json::json;

#[test]
fn signed_expiration_boundaries() -> Result<()> {
    let now = 1_800_000_000_000;
    let root = Identity::generate("root");
    let (_, pairing) = generate_device("desk".into(), "desk".into(), 1, now, 600)?;
    let end = now + MAX_AUTHORIZATION_LIFETIME_MS;
    let cert = authorize_device(&root, &pairing, &pairing.challenge, now, end)?;
    let roster = create_roster(&root, 1, vec![cert.clone()], vec![], now, end)?;
    let shorter = create_roster(&root, 1, vec![cert.clone()], vec![], now, now + 600_000)?;
    for (delta, allowed) in [(0, true), (1, false), (2, false)] {
        let at = now + 599_999 + delta;
        ensure!(verify_pairing_request(&pairing, at).is_ok() == allowed);
        ensure!(authorize_device(&root, &pairing, &pairing.challenge, at, end).is_ok() == allowed);
        ensure!(verify_roster(&shorter, &root.public, 1, at).is_ok() == allowed);
        ensure!(verify_certificate(&cert, &root.public, at).is_ok());
        let at = end - 1 + delta;
        ensure!(verify_certificate(&cert, &root.public, at).is_ok() == allowed);
        ensure!(verify_active_certificate(&cert, &roster, at).is_ok() == allowed);
    }
    ensure!(authorize_device(&root, &pairing, &pairing.challenge, now, end + 1).is_err());
    ensure!(create_roster(&root, 2, vec![cert], vec![], now, end + 1).is_err());
    Ok(())
}

#[test]
fn exact_event_byte_budget_and_followup() -> Result<()> {
    let now = 1_800_000_000_000;
    let root = Identity::generate("root");
    let make = |id: &str| -> Result<_> {
        let (key, pairing) = generate_device(id.into(), id.into(), 1, now, 600)?;
        Ok((
            key,
            authorize_device(&root, &pairing, &pairing.challenge, now, now + 86_400_000)?,
        ))
    };
    let (left, a) = make("left")?;
    let (right, b) = make("right")?;
    let roster = create_roster(
        &root,
        1,
        vec![a.clone(), b.clone()],
        vec![],
        now,
        now + 86_400_000,
    )?;
    let sender = RosterEntry(&a, &roster);
    let receiver = RosterEntry(&b, &roster);
    let peer = Identity::generate("peer");
    let mut counter = 0;
    for kind in ["chat_text", "contact_sync"] {
        for size in [
            MAX_EVENT_BYTES - 1,
            MAX_EVENT_BYTES,
            MAX_EVENT_BYTES + 1,
            2048,
        ] {
            counter += 1;
            let is_chat = kind == "chat_text";
            let peer_id = &peer.public.key_id;
            let own = &root.public.key_id;
            let mut event = MultiDeviceEvent {
                version: MULTIDEVICE_VERSION,
                logical_message_id: format!("size-{counter}"),
                conversation_id: if is_chat {
                    format!("account:{}:{}", own.min(peer_id), own.max(peer_id))
                } else {
                    own.clone()
                },
                sender_account_id: own.clone(),
                recipient_account_id: if is_chat {
                    peer_id.clone()
                } else {
                    own.clone()
                },
                sender_device_id: a.device_id.clone(),
                sender_device_generation: 1,
                event_kind: kind.into(),
                created_at_unix_ms: now,
                payload: if is_chat {
                    json!({"text":"","peer_account_contact":peer.public})
                } else {
                    json!({"contacts":[{"contact":peer.public,"revision":counter,"author_device_id":a.device_id,"remark":"","deleted":false}]})
                },
            };
            let fill = size - serde_json::to_vec(&event)?.len();
            let body = "文".repeat(fill / 3) + &"x".repeat(fill % 3);
            if is_chat {
                event.payload["text"] = json!(body)
            } else {
                event.payload["contacts"][0]["remark"] = json!(body)
            };
            ensure!(serde_json::to_vec(&event)?.len() == size);
            let result = seal(&left, sender, receiver, &event, counter, now);
            if size > MAX_EVENT_BYTES {
                ensure!(
                    result
                        .unwrap_err()
                        .to_string()
                        .contains("event size limit exceeded")
                );
                continue;
            }
            let envelope = result?;
            let opened = open(
                &right,
                receiver,
                sender,
                envelope["envelope_b64"].as_str().unwrap(),
                now,
            )?;
            ensure!(
                opened["event"] == serde_json::to_value(&event)?
                    && opened["message_counter"] == counter
            );
        }
    }
    Ok(())
}
