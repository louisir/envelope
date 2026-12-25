use super::*;

const NOW: u64 = 1_791_388_800_000;
const END: u64 = NOW + 86_400_000;

fn device(root: &Identity, id: &str) -> (Identity, DeviceCertificate) {
    let (identity, request) = generate_device(id.into(), id.into(), 1, NOW, 600).unwrap();
    let certificate = authorize_device(root, &request, &request.challenge, NOW, END).unwrap();
    (identity, certificate)
}

fn roster(root: &Identity, certificates: &[DeviceCertificate]) -> DeviceRoster {
    create_roster(root, 1, certificates.to_vec(), vec![], NOW, END).unwrap()
}

fn event(sender: &DeviceCertificate, recipient: &DeviceCertificate) -> MultiDeviceEvent {
    MultiDeviceEvent {
        version: 1,
        logical_message_id: "logical-1".into(),
        conversation_id: crate::conversation_id(
            &sender.root_contact.key_id,
            &recipient.root_contact.key_id,
        ),
        sender_account_id: sender.root_contact.key_id.clone(),
        recipient_account_id: recipient.root_contact.key_id.clone(),
        sender_device_id: sender.device_id.clone(),
        sender_device_generation: sender.generation,
        event_kind: "chat_text".into(),
        created_at_unix_ms: NOW,
        payload: json!({"text":"Hello independently"}),
    }
}

#[test]
fn pairing_requires_confirmed_challenge_and_device_proof() {
    let root = Identity::generate("account");
    let (_, mut request) =
        generate_device("Windows".into(), "windows".into(), 1, NOW, 600).unwrap();
    assert!(authorize_device(&root, &request, "wrong", NOW, END).is_err());
    assert!(authorize_device(&root, &request, &request.challenge, NOW + 600_000, END).is_err());
    request.device_contact = Identity::generate("substituted").contact();
    assert!(authorize_device(&root, &request, &request.challenge, NOW, END).is_err());
}

#[test]
fn device_proof_is_checked_at_grant_time_and_legacy_certificates_stay_verifiable() {
    let root = Identity::generate("account");
    let (_, mut certificate) = device(&root, "android");
    assert!(certificate.pairing_proof.is_some());
    verify_certificate(&certificate, &root.contact(), NOW + 3_600_000).unwrap();
    certificate
        .pairing_proof
        .as_mut()
        .unwrap()
        .created_at_unix_ms -= 1;
    certificate.signature =
        sign_context_payload(&root, CERTIFICATE_CONTEXT, &unsigned(&certificate).unwrap()).unwrap();
    assert!(verify_certificate(&certificate, &root.contact(), NOW).is_err());

    certificate.pairing_proof = None;
    certificate.signature =
        sign_context_payload(&root, CERTIFICATE_CONTEXT, &unsigned(&certificate).unwrap()).unwrap();
    let legacy = serde_json::to_value(&certificate).unwrap();
    assert!(legacy.get("pairing_proof").is_none());
    let parsed = serde_json::from_value(legacy).unwrap();
    verify_certificate(&parsed, &root.contact(), NOW).unwrap();
}

#[test]
fn maximum_event_round_trips_with_padding_and_authentication_tag() {
    let root = Identity::generate("account");
    let (identity, sender) = device(&root, "android");
    let (receiver, recipient) = device(&root, "windows");
    let roster = roster(&root, &[sender.clone(), recipient.clone()]);
    let mut message = event(&sender, &recipient);
    message.payload = json!({"text":""});
    let room = MAX_EVENT_BYTES - serde_json::to_vec(&message).unwrap().len();
    message.payload["text"] = Value::String("x".repeat(room));
    let encrypted = seal(
        &identity,
        RosterEntry(&sender, &roster),
        RosterEntry(&recipient, &roster),
        &message,
        1,
        NOW,
    )
    .unwrap();
    let opened = open(
        &receiver,
        RosterEntry(&recipient, &roster),
        RosterEntry(&sender, &roster),
        encrypted["envelope_b64"].as_str().unwrap(),
        NOW,
    )
    .unwrap();
    assert_eq!(
        opened["event"]["payload"]["text"].as_str().unwrap().len(),
        room
    );
    message.payload["text"] = Value::String("x".repeat(room + 1));
    assert!(
        seal(
            &identity,
            RosterEntry(&sender, &roster),
            RosterEntry(&recipient, &roster),
            &message,
            2,
            NOW
        )
        .is_err()
    );
}

#[test]
fn independent_device_keys_and_certificates_bind_both_public_keys() {
    let root = Identity::generate("account");
    let (android, a) = device(&root, "android");
    let (windows, w) = device(&root, "windows");
    assert_ne!(android.signing_secret, windows.signing_secret);
    assert_ne!(android.agreement_secret, windows.agreement_secret);
    assert_ne!(root.signing_secret, windows.signing_secret);
    assert_ne!(root.agreement_secret, windows.agreement_secret);
    verify_certificate(&a, &root.contact(), NOW).unwrap();
    let mut wrong = w.clone();
    wrong.device_contact.agreement_public = a.device_contact.agreement_public.clone();
    assert!(verify_certificate(&wrong, &root.contact(), NOW).is_err());
    wrong = w.clone();
    wrong.generation += 1;
    assert!(verify_certificate(&wrong, &root.contact(), NOW).is_err());
    assert!(verify_certificate(&w, &Identity::generate("other").contact(), NOW).is_err());
    assert!(verify_certificate(&w, &root.contact(), END).is_err());
}

#[test]
fn roster_rejects_rollback_tampering_duplicates_and_revocation_overlap() {
    let root = Identity::generate("account");
    let (_, a) = device(&root, "android");
    let (_, w) = device(&root, "windows");
    let r = roster(&root, &[a.clone(), w.clone()]);
    verify_roster(&r, &root.contact(), 1, NOW).unwrap();
    assert!(verify_roster(&r, &root.contact(), 2, NOW).is_err());
    let mut modified = r.clone();
    modified.devices.pop();
    assert!(verify_roster(&modified, &root.contact(), 0, NOW).is_err());
    assert!(create_roster(&root, 1, vec![a.clone(), a.clone()], vec![], NOW, END).is_err());
    assert!(
        create_roster(
            &root,
            1,
            vec![a.clone()],
            vec![a.device_id.clone()],
            NOW,
            END
        )
        .is_err()
    );
    assert!(
        create_roster(
            &root,
            1,
            vec![a.clone()],
            vec!["old".into(), "old".into()],
            NOW,
            END
        )
        .is_err()
    );
    let revoked = create_roster(&root, 2, vec![a], vec![w.device_id.clone()], NOW, END).unwrap();
    assert!(verify_active_certificate(&w, &revoked, NOW).is_err());
}

#[test]
fn self_mirrors_cannot_mix_pre_and_post_revocation_rosters() {
    let root = Identity::generate("account");
    let (sender, a) = device(&root, "android");
    let (recipient, w) = device(&root, "windows");
    let old = roster(&root, &[a.clone(), w.clone()]);
    let new = create_roster(
        &root,
        2,
        vec![w.clone()],
        vec![a.device_id.clone()],
        NOW,
        END,
    )
    .unwrap();
    let event = event(&a, &w);
    let mirror = seal(
        &sender,
        RosterEntry(&a, &old),
        RosterEntry(&w, &old),
        &event,
        1,
        NOW,
    )
    .unwrap();
    assert!(
        seal(
            &sender,
            RosterEntry(&a, &old),
            RosterEntry(&w, &new),
            &event,
            1,
            NOW
        )
        .is_err()
    );
    assert!(
        open(
            &recipient,
            RosterEntry(&w, &new),
            RosterEntry(&a, &old),
            mirror["envelope_b64"].as_str().unwrap(),
            NOW
        )
        .is_err()
    );
}

#[test]
fn normal_delivery_and_self_mirror_keep_logical_account_identity() {
    let alice = Identity::generate("Alice account");
    let bob = Identity::generate("Bob account");
    let (android, a) = device(&alice, "android");
    let (windows, w) = device(&alice, "windows");
    let (bob_windows, b) = device(&bob, "bob-windows");
    let alice_roster = roster(&alice, &[a.clone(), w.clone()]);
    let bob_roster = roster(&bob, std::slice::from_ref(&b));
    let message = event(&a, &b);
    let outgoing = seal(
        &android,
        RosterEntry(&a, &alice_roster),
        RosterEntry(&b, &bob_roster),
        &message,
        1,
        NOW,
    )
    .unwrap();
    let mirror = seal(
        &android,
        RosterEntry(&a, &alice_roster),
        RosterEntry(&w, &alice_roster),
        &message,
        2,
        NOW,
    )
    .unwrap();
    assert_eq!(outgoing["sender_key_id"], a.device_contact.key_id);
    assert_eq!(outgoing["recipient_key_id"], b.device_contact.key_id);
    assert_ne!(outgoing["envelope_id"], mirror["envelope_id"]);
    let incoming = open(
        &bob_windows,
        RosterEntry(&b, &bob_roster),
        RosterEntry(&a, &alice_roster),
        outgoing["envelope_b64"].as_str().unwrap(),
        NOW,
    )
    .unwrap();
    let incoming_mirror = open(
        &windows,
        RosterEntry(&w, &alice_roster),
        RosterEntry(&a, &alice_roster),
        mirror["envelope_b64"].as_str().unwrap(),
        NOW,
    )
    .unwrap();
    assert_eq!(incoming["event"], incoming_mirror["event"]);
    assert_eq!(incoming["event"]["sender_account_id"], alice.public.key_id);
    assert_eq!(incoming["event"]["recipient_account_id"], bob.public.key_id);
    assert_eq!(
        incoming["event"]["conversation_id"],
        crate::conversation_id(&alice.public.key_id, &bob.public.key_id)
    );
    // Windows independently sends with its own secret; root/Android identities
    // are only fixtures used for initial authorization, not send parameters.
    let reply = event(&w, &b);
    let sent_by_windows = seal(
        &windows,
        RosterEntry(&w, &alice_roster),
        RosterEntry(&b, &bob_roster),
        &reply,
        1,
        NOW,
    )
    .unwrap();
    open(
        &bob_windows,
        RosterEntry(&b, &bob_roster),
        RosterEntry(&w, &alice_roster),
        sent_by_windows["envelope_b64"].as_str().unwrap(),
        NOW,
    )
    .unwrap();
}

#[test]
fn open_rejects_wrong_recipient_tamper_revoked_sender_and_invalid_accounts() {
    let alice = Identity::generate("Alice");
    let bob = Identity::generate("Bob");
    let charlie = Identity::generate("Charlie");
    let (a_identity, a) = device(&alice, "a");
    let (b_identity, b) = device(&bob, "b");
    let (c_identity, c) = device(&charlie, "c");
    let ar = roster(&alice, std::slice::from_ref(&a));
    let br = roster(&bob, std::slice::from_ref(&b));
    let cr = roster(&charlie, std::slice::from_ref(&c));
    let message = event(&a, &b);
    let encrypted = seal(
        &a_identity,
        RosterEntry(&a, &ar),
        RosterEntry(&b, &br),
        &message,
        1,
        NOW,
    )
    .unwrap();
    let ciphertext = encrypted["envelope_b64"].as_str().unwrap();
    assert!(
        open(
            &c_identity,
            RosterEntry(&c, &cr),
            RosterEntry(&a, &ar),
            ciphertext,
            NOW
        )
        .is_err()
    );
    let mut bytes = decode_bytes(ciphertext, "test").unwrap();
    bytes[45] ^= 1;
    assert!(
        open(
            &b_identity,
            RosterEntry(&b, &br),
            RosterEntry(&a, &ar),
            &encode_bytes(&bytes),
            NOW
        )
        .is_err()
    );
    let revoked = create_roster(&alice, 2, vec![], vec![a.device_id.clone()], NOW, END).unwrap();
    assert!(
        open(
            &b_identity,
            RosterEntry(&b, &br),
            RosterEntry(&a, &revoked),
            ciphertext,
            NOW
        )
        .is_err()
    );
    let mut wrong = message.clone();
    wrong.sender_account_id = charlie.public.key_id.clone();
    assert!(
        seal(
            &a_identity,
            RosterEntry(&a, &ar),
            RosterEntry(&b, &br),
            &wrong,
            1,
            NOW
        )
        .is_err()
    );
    assert!(
        seal(
            &a_identity,
            RosterEntry(&a, &ar),
            RosterEntry(&c, &cr),
            &message,
            1,
            NOW
        )
        .is_err()
    );
}

#[test]
fn json_generation_returns_only_independent_private_identity_and_checks_schema() {
    let generated = command(
        &json!({"op":"generate_device","display_name":"Windows","device_id":"windows",
        "generation":1,"now_unix_ms":NOW,"pairing_ttl_seconds":600})
        .to_string(),
    )
    .unwrap();
    let identity: Identity =
        serde_json::from_str(generated["identity_json"].as_str().unwrap()).unwrap();
    identity.validate().unwrap();
    assert_eq!(
        generated["device_contact"]["key_id"],
        identity.public.key_id
    );
    assert!(generated.get("root_identity_json").is_none());
    assert!(
        command(
            &json!({"op":"generate_device","display_name":"Windows","device_id":"windows",
        "generation":1,"now_unix_ms":NOW,"pairing_ttl_seconds":600,"extra":"reject"})
            .to_string()
        )
        .is_err()
    );
}

#[test]
fn limits_bound_authorization_lifetimes_device_count_and_safe_json_numbers() {
    let root = Identity::generate("account");
    let (identity, a) = device(&root, "android");
    let r = roster(&root, std::slice::from_ref(&a));
    assert!(generate_device("x".into(), "x".into(), MAX_SAFE_JSON_INTEGER + 1, NOW, 600).is_err());
    assert!(generate_device("x".into(), "x".into(), 1, MAX_SAFE_JSON_INTEGER, 600).is_err());
    assert!(create_roster(&root, MAX_SAFE_JSON_INTEGER + 1, vec![], vec![], NOW, END).is_err());
    assert!(
        create_roster(
            &root,
            1,
            vec![],
            vec![],
            NOW,
            NOW + MAX_AUTHORIZATION_LIFETIME_MS + 1
        )
        .is_err()
    );
    let mut devices = vec![a.clone()];
    for index in 1..=MAX_ACTIVE_DEVICES {
        devices.push(device(&root, &format!("device-{index}")).1);
    }
    assert!(create_roster(&root, 1, devices, vec![], NOW, END).is_err());
    let message = event(&a, &a);
    assert!(
        seal(
            &identity,
            RosterEntry(&a, &r),
            RosterEntry(&a, &r),
            &message,
            MAX_SAFE_JSON_INTEGER + 1,
            NOW
        )
        .is_err()
    );
}
