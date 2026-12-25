# Windows offscreen acceptance

This WinExe hosts the product `ChatPage`, `MainWindowViewModel`, `EnvelopeUiService`,
client engine and DPAPI-protected state. It does not start the product shell,
create a window or tray icon, use the clipboard, register file associations,
send keyboard or mouse events, or install certificates. The desktop, login,
notifications, real screen presentation, first-run experience, and manual
pairing still require separate evidence.

## Build

Run from `apps/envelope_windows` with the candidate's matching
`target/release/envelope_ffi.dll` already built. Use a fresh output directory
per candidate. Verify the DLL and binary hashes before and after transfer.

```powershell
$base = Join-Path $env:LOCALAPPDATA 'EnvelopeAcceptance'
$project = 'Envelope.Windows.Acceptance/Envelope.Windows.Acceptance.csproj'
dotnet publish $project -c Release -r win-x64 -p:SelfContained=true -warnaserror --artifacts-path "$base/build-live" -o "$base/windows-live"
```

For a local no-network rendering check, build a separate executable with
`-p:VerifyOffscreen=true`. This replaces the command loop at compile time.
It creates two disposable test identities, exercises the send button command,
verifies rendering while the engine holds its synchronization gate, receives
12 messages beyond the initial viewport, then reopens the same encrypted
state in a fresh engine. It replays one envelope, sends two new commands
with identical text, and receives one new message. Check `out/ready.json`
for `offline_test=true`, `ok=true`, `received=13`, `visible=13`, `late_ack_ok=true`,
`rendered_before_gate_release=true`, `restart_audit_ok=true`, `monotonic_ok=true`
and `windows=0`. The offscreen check brackets all events using the two
responses in `out/clock-start.json` and `out/clock-end.json`.
The test simulates one delayed replication confirmation after two seconds
and checks that 12 unconfirmed receipts still have null timestamps on exit.
Keep these results separate from live device results.

```powershell
dotnet publish $project -c Release -r win-x64 -p:SelfContained=true -p:VerifyOffscreen=true -warnaserror --artifacts-path "$base/build-check" -o "$base/windows-check"
$run = Join-Path $base ([guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $run | Out-Null
$env:DOTNET_DISABLE_GUI_ERRORS = '1'
Start-Process -WindowStyle Hidden -FilePath "$base/windows-check/Envelope.Windows.Acceptance.exe" -ArgumentList ('"' + $run + '"') -Wait
Get-Content -LiteralPath "$run/out/ready.json"
```

## Fixture and commands

Use a new absolute directory for each client and run. Restrict it to the test
account before copying files. Never use a personal profile or production
credentials. `fixture.json` is the **private** per-device document from the
isolated server fixture. Keep it outside Git, the evidence archive and the
public app package. No two running processes may share a device identity.
The file contains the signed device certificate and both account directories,
the two public root contacts, the device identity and the cluster bootstrap.
The test client persists that device in its own Windows secure store. A restart
reuses the original encrypted state, counters and pending messages.

Provide `config.json` with `admin_public`, `cluster_id` and `bootstrap_urls`
matching the fixture. Add `tls_sha256` as the 64-digit hexadecimal SHA-256
digest of the DER leaf certificate. All requests, including discovery, must
use one of the two configured HTTPS origins on 127.0.0.1. Both must present
the same pinned certificate. No system proxy or redirects are used.

Start `Envelope.Windows.Acceptance.exe` with the absolute run directory as
its sole argument and `-WindowStyle Hidden`. Set `DOTNET_DISABLE_GUI_ERRORS=1`
in the launching process. Wait for `out/ready.json` with the new PID and
`ok=true` after the first authenticated sync. An error result contains the
stage and error class. The program only performs that startup sync and the
normal product automation loop. Commands cannot force a mailbox pull.

Write one UTF-8 JSON command under a temporary name inside `in` and atomically
rename to `<id>.json`. Use distinct file-safe IDs, excluding `ready` and
`fatal`. The response appears as `out/<id>.json`. The peer must be the public
account key from the fixture. Send a unique single-line `LAB` test marker per
command. Do not place personal messages or keys in a marker.

```json
{"id":"p01","op":"ping"}
{"id":"c01","op":"clock"}
{"id":"m01","op":"send","text":"LAB-run42-UW-0001","recipient_key_id":"<peer-account-key-id>"}
{"id":"audit01","op":"inspect"}
{"id":"exit01","op":"stop"}
```

Wait for the process to exit after a stop response. Never reuse the same
command ID. If a process stops before reporting an operation, reconcile its
state and events before retrying. A `claims/<id>.send` file prevents another
execution after an interrupted send. An unanswered claim returns
`incomplete_previous_send` on restart. Two fresh command IDs may submit
the same text.

After a result is committed to `out/<id>.json`, the worker moves its input
from `in/<id>.json` to `completed/<id>.json` within this run. This also
archives previously completed inputs at startup. The output remains the
completion marker. If the move fails or a file already exists at the
destination, the original input is preserved and skipped.

## Resume and check persistence

To resume an existing session after stopping, use the original run directory
and Windows account. Preserve the encrypted state, fixture, command files,
claims, results and event journal. Verify that the PID in `out/ready.json`
matches the new process and that the session ID has changed. Confirm with a
fresh ping. The client rejects a mismatched device or account.

`inspect` rereads the encrypted state and reports visible LAB message rows.
`preexisting` marks rows loaded before the first synchronization of this
process. Such rows do not produce new receipt events. Compare the ID pairs
before and after restarting. `duplicate_envelopes` counts extra rows for an
envelope ID and `duplicate_logical_messages` counts extra rows for a
sender-scoped logical ID on this device. Check `message_count` and
`preexisting_count` independently. A repeated event with only one durable row
indicates duplicate collection. Multiple durable rows with the same ID
indicate a persistence problem. A durable row without a corresponding event
has no timing evidence. Check `ack_replicated` for current receipt status.

## Time measurements

`events.jsonl` records UTC Unix milliseconds on the local host. Measure clock
offset and uncertainty separately using the `ping` replies before comparing
different machines. A missing observation or timeout is unverified.

| Field | Observation |
| --- | --- |
| `click_ms` | Immediately before executing the button's bound command |
| `feedback_ms` | The offscreen button reports its sending status and a separate render of that control produced pixels |
| `queued_ms` | First completed encrypted save of the outgoing logical message and device envelopes |
| `stored_ms` | First completed encrypted save containing the received message |
| `visible_ms` | Offscreen render completed and the matching message text control intersects the list viewport |
| `ack_ms` | Local encrypted state contains the signed recipient result with replication confirmed, when observed |

Each event also carries `mono_session`, the 32 lowercase hexadecimal digits
of this process's `session_id`. The client reads its single continuous
`Stopwatch` alongside UTC at each observation. Sends include
`click_mono_ms`, `feedback_mono_ms` and `queued_mono_ms`. Initial visibility
and final receipt records carry identical `stored_mono_ms` and
`visible_mono_ms`. Final receipts add `ack_mono_ms`. Missing feedback or
confirmation stays null in both clocks. A final flush reuses recorded
times and never assigns a receipt time based on shutdown.

For each `clock` probe, record the controller's own monotonic time before
submitting the file and after receiving its matching reply. The reply has
`ok`, `id`, `pid`, `session_id`, `now_ms`, `mono_session`, `mono_ms` and
`surface=wpf_offscreen`. Use only probes from that process for its events.
Keep the round-trip uncertainty of the command channel. Restarting the worker
changes the clock session. Do not directly subtract readings across workers
or use the diagnostic phase log's elapsed time in place of the event clock.
An offscreen render remains an offscreen observation.

The first completed render immediately appends one `type=visible` event.
After confirmation of a signed receipt in encrypted storage, the worker
appends one `type=receive` event with the original `stored_ms` and
`visible_ms` plus the first observed `ack_ms`. If confirmation comes before
rendering, both events are written at render time and the earlier ACK time
is preserved. An item may leave the viewport while waiting for confirmation.

There is no fixed ACK timeout. On graceful stop the worker awaits the
automation loop, then emits a final `receive` with `ack_ms=null` for each
visible message still lacking confirmation. Wait for process exit before
reading final results. A crash may leave a `visible` record without a
`receive`. Do not infer a missing timestamp from a subsequent audit.

Group these events by device and envelope ID. Check the logical ID,
direction and text, accept each event type at most once, and require
matching timestamps wherever fields are repeated. Count the pair as a
single delivery. The LAN report in `scripts/acceptance_live_report.py`
already aggregates observations in this way.

Send responses include `stages` with UTC `at_ms` values. `engine` marks entry
under the client lock, followed by completion of `own_roster`, `contacts`,
`peer_roster`, counter reservation (`counters`), encryption (`sealed`), durable
batch creation (`staged`) and each transport attempt (`target`). Each `save`
also includes `start_ms` for encrypted storage. Saves before `engine` may
belong to background synchronization. These timestamps exclude message
contents, directory data, contacts, keys and authentication material.

Up to three independently signed uploads of a staged batch can be in
flight together. A `target` entry marks completion of serial processing
for that child, including any durable receipt update. The interval between
two consecutive `target` entries cannot measure a single network round trip.

### Diagnostic phases

The separate, append-only `phases.jsonl` records timings for the isolated
client. Preserve every first send when comparing runs. Each line includes
the random `session_id`, UTC `at_ms`, process-local elapsed microseconds
`elapsed_us`, a fixed `stage` label, a local numeric `request` and an HTTP
`status` when available. Zero means the numeric field is unused. No message
body, private key, URL, HTTP header, actor or authentication data is included.
The writer drains the queue independently and flushes on graceful shutdown.
Missing phases are unobserved. Do not use diagnostic phases as delivery
evidence or compare elapsed clocks across devices.

* Group HTTP records by session and positive request number. Each request
  starts with `http_store`, `http_roster`, `http_pull`, `http_wait`,
  `http_results`, `http_delivery`, `http_config`, `http_leader` or `http_other`.
  `http_headers` marks arrival of response headers. `http_body` marks the
  end of body reading. `http_end` also runs on failures. A retry has its
  own request number. `busy_wait` and `rediscover` identify server responses
  that triggered a retry delay or renewed discovery.
* For `send`, `sync` and `retry`, compare `_wait` to `_gate` for time
  waiting on the engine. `_released` marks completion of the locked region.
  A cancelled wait may lack a gate entry. `sync_yield` marks an automatic
  pause for a queued send.
* `watch_changed` and `watch_idle` record accepted advisory responses.
  Compare the next sync and pull milestones to understand receiver delays.
  `pull_imported` follows successful import and cleanup. `save_start` and
  `save_done` bracket individual encrypted writes. The actual message
  timestamps remain in `events.jsonl`.

Match the raw `logical_message_id` and per-device `envelope_ids` with
`envelope_id`. A sender's own remote mirror has direction `outgoing`.
An `ok` send response only confirms the local operation. Pair the receipt
evidence and every target device record separately. An offscreen timestamp
cannot establish monitor or human-visible latency.

## Private storage diagnostics

The lab client appends one numeric row to `vault.jsonl` per successful
client-state save after fixture setup. It records no session or message IDs,
paths, error text, content or key data. Match UTC `start_ms` and `at_ms`
to the enclosing `save_start` and `save_done` window in the same run. The
probe begins inside the storage lock after client-state validation and ends
after the key and plaintext are cleared. A missing row has no timing evidence.

* `plaintext_bytes` and `ciphertext_bytes` measure AES-GCM input and output
  without nonce or tag. `file_bytes` includes the full Base64 JSON wrapper.
* `prepare_us`, `serialize_us`, `encrypt_us` and `encode_us` cover directory
  and key setup, private JSON, AES-GCM and the outer envelope in order.
* `open_us`, `write_us`, `drain_us`, `flush_us`, `close_us`, `replace_us` and
  `cleanup_us` cover temporary file setup, write-through, asynchronous flush,
  forced disk flush, stream disposal, atomic replacement and cleanup.
* Each duration uses the same monotonic clock. Their sum is `total_us`.
  Diagnostic files use independent background queues. Stop the lab client
  gracefully to drain both queues before collecting the final rows.

## Optional VM relay

Build `../Envelope.Windows.LabRelay/Envelope.Windows.LabRelay.csproj` with
`-p:LabEndpoint=<approved-private-IPv4>` and the same architecture and runtime
as the host. This separate WinExe binds only 127.0.0.1 on TCP ports 38443 and
38444. It forwards bytes to the same two ports on the build-time test address.
TLS still terminates at the test server. Provide a distinct absolute directory
as the relay's only argument. Start hidden and verify `ready.json` against
the intended address and PID. Create the file `stop` in the relay directory
to close it and verify process exit. Listener readiness alone does not prove
that the upstream is reachable.
