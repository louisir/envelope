# Multi-device FFI contract (initial implementation)

This is the shared Android/Windows contract. New development state only: no migration or legacy interoperability. Account identity remains the existing root `Contact.key_id`; device transport uses a separately generated existing `Identity` and its `Contact.key_id`. A linked device stores its device `identity_json`, public root Contact, certificate and verified rosters. It never needs root private identity for daily messaging.

The C export is `char *envelope_ffi_multidevice_command(const char *request_json)`. Free its result with `envelope_ffi_free_string`. Responses use `{ "ok": true, "value": { ... }, "error": null }` or `{ "ok": false, "value": null, "error": "..." }`. All nested certificates, rosters, requests and events below are JSON objects, not JSON strings. Only private identities are `identity_json` strings. Times, generations, versions and counters are positive safe JSON integers (at most 2^53 - 1). Certificate and roster lifetimes are at most 366 days; pairing requests expire within one hour. Event JSON is at most 4 MiB, leaving room for opaque transport padding. `now_unix_ms` is required on all operations. Operations reject unknown request fields.

## Shared objects

`PairingRequest`:

```json
{"version":1,"device_id":"UUID","device_contact":{"version":1,"display_name":"Windows","signing_public":"base64url","agreement_public":"base64url","key_id":"device-key-id"},"generation":1,"challenge":"random-base64url","created_at_unix_ms":1791388800000,"expires_at_unix_ms":1791389400000,"signature":"device-signature"}
```

`DeviceCertificate`:

```json
{"version":1,"root_contact":{"version":1,"display_name":"Alice","signing_public":"base64url","agreement_public":"base64url","key_id":"account-key-id"},"device_id":"UUID","device_contact":{"version":1,"display_name":"Windows","signing_public":"base64url","agreement_public":"base64url","key_id":"device-key-id"},"generation":1,"pairing_challenge":"same-confirmed-challenge","pairing_proof":{"created_at_unix_ms":1791388800000,"expires_at_unix_ms":1791389400000,"signature":"device-signature"},"granted_at_unix_ms":1791388800000,"expires_at_unix_ms":1822924800000,"signature":"root-signature"}
```

New registrations require the device's signed pairing proof. The verifier reconstructs the original pairing request from the certificate and checks it at grant time. The root signature covers this proof. Previously registered certificates may omit it and retain their original signed representation. Upgrade the server and both clients together before granting new devices. Older strict deserializers cannot read the new field.

`DeviceRoster`:

```json
{"version":1,"root_contact":{"version":1,"display_name":"Alice","signing_public":"base64url","agreement_public":"base64url","key_id":"account-key-id"},"roster_version":1,"issued_at_unix_ms":1791388800000,"expires_at_unix_ms":1822924800000,"devices":["DeviceCertificate objects"],"revoked_device_ids":[],"signature":"root-signature"}
```

The roster contains at most 8 active certificates, with unique device IDs, device key IDs and both device public keys. It contains at most 256 revoked IDs. Revoked device IDs cannot appear as active. A removed/revoked device must use a fresh device ID on re-linking. The root signs the entire ordered roster. Persist the verified version watermark before applying the roster. Never trust an unverified network roster. All certificates are verified at the operation's `now_unix_ms`, including expiration. Certificate and roster root Contacts must match the expected account keys, not merely a display name.

`MultiDeviceEvent`:

```json
{"version":1,"logical_message_id":"UUID-or-stable-event-id","conversation_id":"stable-account-conversation-id","sender_account_id":"sender-root-key-id","recipient_account_id":"peer-root-key-id","sender_device_id":"UUID","sender_device_generation":1,"event_kind":"chat_text","created_at_unix_ms":1791388800000,"payload":{"text":"hello","peer_account_contact":{"version":1,"display_name":"Bob","signing_public":"base64url","agreement_public":"base64url","key_id":"peer-root-key-id"}}}
```

`payload` is arbitrary JSON. `event_kind` may also be `chat_file`, `group_event`, `contact_sync`, `read_sync`, `history_sync`, etc. This layer authenticates/encrypts it; application-specific semantics remain the caller's responsibility. A self mirror retains the original sender/recipient account IDs, conversation ID and logical message ID. Target recipient certificate can belong either to `recipient_account_id` (normal delivery) or `sender_account_id` (own other-device mirror). Display and application deduplication use logical message ID, never the transport envelope ID. Reject duplicate logical IDs with conflicting authenticated content; this FFI has no persistent database and does not itself deduplicate.

## Operations

1. `generate_device`

Request: `{ "op":"generate_device", "display_name":"Windows", "device_id":"UUID", "generation":1, "now_unix_ms":1791388800000, "pairing_ttl_seconds":600 }`.

Result: `{ "identity_json":"private device Identity JSON", "device_contact":Contact, "pairing_request":PairingRequest }`.

`device_id` and generation are caller-chosen and required. The pairing challenge is generated securely. The device signs the request as proof of possession. This also applies to the first/root device: generate its independent device identity, then authorize it using the root.

2. `authorize_device`

Request: `{ "op":"authorize_device", "root_identity_json":"private root Identity JSON", "pairing_request":PairingRequest, "confirmed_challenge":"exact challenge from confirmed pairing UI", "now_unix_ms":1791388800000, "certificate_expires_at_unix_ms":1822924800000 }`.

Result: `{ "certificate":DeviceCertificate }`.

The request signature, challenge equality and request lifetime are verified before the root signs. The approval UI must show/confirm this exact request before calling this operation. Do not accept arbitrary remote requests automatically.

3. `create_roster`

Request: `{ "op":"create_roster", "root_identity_json":"private root Identity JSON", "roster_version":1, "devices":[DeviceCertificate], "revoked_device_ids":[], "now_unix_ms":1791388800000, "roster_expires_at_unix_ms":1822924800000 }`.

Result: `{ "roster":DeviceRoster }`.

The root owner increments the version on each mutation. Caller serializes mutations and persists the new signed roster before publication.

4. `verify_certificate`

Request: `{ "op":"verify_certificate", "certificate":DeviceCertificate, "expected_root_contact":Contact, "now_unix_ms":1791388800000 }`.

Result: `{ "certificate":DeviceCertificate, "valid":true }`. This verifies the certificate signature/lifetime only. Active/revoked membership requires a verified roster.

5. `verify_roster`

Request: `{ "op":"verify_roster", "roster":DeviceRoster, "expected_root_contact":Contact, "min_roster_version":1, "now_unix_ms":1791388800000 }`.

Result: `{ "roster":DeviceRoster, "valid":true }`. Versions below the supplied persisted watermark are rejected. Callers must additionally reject different signed content for an already stored equal version.

6. `seal`

Request: `{ "op":"seal", "device_identity_json":"private sending device Identity JSON", "sender_certificate":DeviceCertificate, "sender_roster":DeviceRoster, "recipient_certificate":DeviceCertificate, "recipient_roster":DeviceRoster, "event":MultiDeviceEvent, "message_counter":1, "now_unix_ms":1791388800000 }`.

Result: `{ "envelope_b64":"opaque ciphertext", "envelope_id":"unique transport ID", "sender_key_id":"sender DEVICE contact key ID", "recipient_key_id":"recipient DEVICE contact key ID", "transport_conversation_id":"device conversation ID", "created_at_unix_ms":1791388800000, "message_counter":1, "event":MultiDeviceEvent }`.

Both device certificates must match active certificates in their verified supplied rosters; sender identity must match the sending device certificate. Event sender account/device/generation must match that certificate. Recipient roster must be for the event recipient account or sender account (self mirror). Transport encryption and signature use existing opaque crypto with device keys. Use returned device key IDs and identity JSON for unchanged HA v2 auth/mailbox operations. Each target has a separately sealed ciphertext/transport envelope but the same logical event. Read the newest authenticated remote roster before fanout; this function cannot enforce a persisted roster watermark unless the caller supplies the latest verified roster.

7. `open`

Request: `{ "op":"open", "device_identity_json":"private receiving device Identity JSON", "recipient_certificate":DeviceCertificate, "recipient_roster":DeviceRoster, "sender_certificate":DeviceCertificate, "sender_roster":DeviceRoster, "envelope_b64":"opaque ciphertext", "now_unix_ms":1791388800000 }`.

Result: `{ "event":MultiDeviceEvent, "envelope_id":"transport ID", "sender_key_id":"sender DEVICE key ID", "recipient_key_id":"recipient DEVICE key ID", "transport_conversation_id":"device conversation ID", "message_counter":1 }`.

Locate the sender certificate from the sender device transport key ID in a verified cached/network account roster. `open` verifies both roster memberships, device ownership, ciphertext integrity/signature and the authenticated event account/device/generation/audience. `recipient_account_id` can differ from local root only for a self mirror whose sender account is the local root. Use the event account IDs for chats, contacts and groups. Persist message and replay state before signing a device HA delivery result. A device ACK must never imply another device has received its separately addressed ciphertext.

## Initial application event rules

The current client source accepts `chat_text` and same-account `contact_sync` and `read_sync`. Upgrade both clients together before testing these events.

- `read_sync` is a private, same-account event sent only to other active devices through the authenticated device outbox. Sender, recipient and conversation must all equal the local root account ID. Use `payload.read_ids` with 1–128 distinct IDs. Each ID combines the original remote sender root and the logical message ID, each 32 hexadecimal characters, joined by a colon. Queue local reads durably, retire the intent with the encrypted outbox commit and merge IDs as a set. If a read arrives first, persist it until the matching inbound message arrives. Never clear a whole conversation from a remote event, echo a received read, use it as a delivery receipt, or accept it as a binding snapshot. The generic FFI also permits future event kinds, but this does not authorize their use in the current clients.

- `chat_text.conversation_id` is `account:` followed by the two root account IDs in ordinal ascending order, joined with `:`. `payload.text` is a nonblank string. `payload.peer_account_contact` is the recipient's public root Contact and must match `recipient_account_id`. A self mirror uses exactly the same event and conversation. Both device certificates for a self mirror must come from the same verified account roster. A provisional peer learned from a mirror has no contact revision until the authoritative contact entry arrives.
- `contact_sync` sender, recipient and conversation all identify the local root account. `payload.contacts` contains entries `{contact, remark, revision, author_device_id, deleted?}`. `revision` is a positive safe JSON integer. `deleted` defaults to false; true is a retained deletion tombstone. Authors are active or previously revoked device IDs in the root-signed roster. A snapshot may forward another authorized device's entry.
- Entries converge by `(revision, author_device_id)` in ascending ordinal order, and the greatest stamp wins. Equal stamps with different content are rejected. Each local edit advances a persisted Lamport clock above all observed revisions. Tombstones participate in snapshots; an explicit re-add must carry a greater stamp.
- Business deduplication keys are `(sender_account_id, logical_message_id)`. Transport replay keys include the recipient and sender device identities and counter. Reject conflicting content rather than acknowledging an ignored insert.
- After `open`, compare its `envelope_id` to the HA binding before any business effect. Invalid audience, private conversation, unsupported kind, revoked sender or authenticated content conflict is a permanent rejection. Network and disk failures remain retryable. Commit message/contact effects, logical deduplication, replay state and the delivery descriptor atomically before producing a Delivered result.

Binding completion is public JSON `{kind:"envelope.device-link",version:1,pairing_request,certificate,roster,contacts_envelope_b64,contacts_sender_key_id}`. The contact snapshot is an ordinary `contact_sync` event sealed for the newly authorized device. Private device identity remains on the requesting device; no root private key appears in the completion package.
