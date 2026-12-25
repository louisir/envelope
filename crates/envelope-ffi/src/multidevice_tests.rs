use super::*;
use serde_json::{Value, json};

const NOW: u64 = 1_791_388_800_000;
const END: u64 = NOW + 86_400_000;

fn call(value: Value) -> Value {
    let input = CString::new(value.to_string()).unwrap();
    let output = unsafe { envelope_ffi_multidevice_command(input.as_ptr()) };
    let response: Value =
        serde_json::from_str(unsafe { CStr::from_ptr(output) }.to_str().unwrap()).unwrap();
    unsafe { envelope_ffi_free_string(output) };
    assert_eq!(response["ok"], true, "{}", response["error"]);
    response["value"].clone()
}

fn generate(id: &str) -> Value {
    call(
        json!({"op":"generate_device","display_name":id,"device_id":id,
        "generation":1,"now_unix_ms":NOW,"pairing_ttl_seconds":600}),
    )
}

fn authorize(root: &str, device: &Value) -> Value {
    call(json!({"op":"authorize_device","root_identity_json":root,
        "pairing_request":device["pairing_request"],"confirmed_challenge":device["pairing_request"]["challenge"],
        "now_unix_ms":NOW,"certificate_expires_at_unix_ms":END}))["certificate"].clone()
}

#[test]
fn ffi_all_multi_device_operations_round_trip_with_device_transport_identity() {
    let alice = envelope_core::Identity::generate("Alice account");
    let bob = envelope_core::Identity::generate("Bob account");
    let a_root = serde_json::to_string(&alice).unwrap();
    let b_root = serde_json::to_string(&bob).unwrap();
    let android = generate("android");
    let windows = generate("windows");
    let bob_device = generate("bob-device");
    let a = authorize(&a_root, &android);
    let w = authorize(&a_root, &windows);
    let b = authorize(&b_root, &bob_device);
    let ar = call(
        json!({"op":"create_roster","root_identity_json":a_root,"roster_version":1,
        "devices":[a,w],"revoked_device_ids":[],"now_unix_ms":NOW,"roster_expires_at_unix_ms":END}),
    )["roster"]
        .clone();
    let br = call(
        json!({"op":"create_roster","root_identity_json":b_root,"roster_version":1,
        "devices":[b],"revoked_device_ids":[],"now_unix_ms":NOW,"roster_expires_at_unix_ms":END}),
    )["roster"]
        .clone();
    assert_eq!(
        call(json!({"op":"verify_certificate","certificate":w,
        "expected_root_contact":alice.public,"now_unix_ms":NOW}))["valid"],
        true
    );
    assert_eq!(
        call(
            json!({"op":"verify_roster","roster":ar,"expected_root_contact":alice.public,
        "min_roster_version":1,"now_unix_ms":NOW})
        )["valid"],
        true
    );
    let event = json!({"version":1,"logical_message_id":"same-logical-event","conversation_id":"account-conversation",
        "sender_account_id":alice.public.key_id,"recipient_account_id":bob.public.key_id,
        "sender_device_id":"windows","sender_device_generation":1,"event_kind":"chat_text",
        "created_at_unix_ms":NOW,"payload":{"text":"Sent while Android is off"}});
    let sealed = call(
        json!({"op":"seal","device_identity_json":windows["identity_json"],"sender_certificate":w,
        "sender_roster":ar,"recipient_certificate":b,"recipient_roster":br,"event":event,
        "message_counter":1,"now_unix_ms":NOW}),
    );
    let opened = call(
        json!({"op":"open","device_identity_json":bob_device["identity_json"],
        "recipient_certificate":b,"recipient_roster":br,"sender_certificate":w,"sender_roster":ar,
        "envelope_b64":sealed["envelope_b64"],"now_unix_ms":NOW}),
    );
    assert_eq!(opened["event"], event);
    assert_eq!(opened["sender_key_id"], windows["device_contact"]["key_id"]);
    assert_ne!(opened["sender_key_id"], alice.public.key_id);
    assert_eq!(
        opened["recipient_key_id"],
        bob_device["device_contact"]["key_id"]
    );
}

#[test]
fn ffi_multi_device_failures_use_existing_error_wrapper_and_free_convention() {
    let output = unsafe { envelope_ffi_multidevice_command(std::ptr::null()) };
    let response: Value =
        serde_json::from_str(unsafe { CStr::from_ptr(output) }.to_str().unwrap()).unwrap();
    unsafe { envelope_ffi_free_string(output) };
    assert_eq!(response["ok"], false);
    assert!(response["value"].is_null());
    assert!(!response["error"].as_str().unwrap().is_empty());
    let input = CString::new(r#"{"op":"not-supported","now_unix_ms":1}"#).unwrap();
    let output = unsafe { envelope_ffi_multidevice_command(input.as_ptr()) };
    let response: Value =
        serde_json::from_str(unsafe { CStr::from_ptr(output) }.to_str().unwrap()).unwrap();
    unsafe { envelope_ffi_free_string(output) };
    assert_eq!(response["ok"], false);
}
