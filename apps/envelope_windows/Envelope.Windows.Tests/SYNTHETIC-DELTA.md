# Synthetic Windows storage experiment

The candidate belongs exclusively to the offline test executable. The desktop
client and the live acceptance worker have no dependency, switch or migration
path to this store. Each test creates fresh temporary directories. The two
commands accept no source directory, key, user state or transport parameters.

```powershell
$env:DOTNET_PROCESSOR_COUNT = '1'
dotnet .\Envelope.Windows.Tests.dll --verify-synthetic-delta
dotnet .\Envelope.Windows.Tests.dll --benchmark-synthetic-delta
```

The benchmark includes the verification suite. It compares the existing
full save to a cumulative patch at 24 points while appending 80 messages to
1,200 synthetic ones. The first writer alternates. Fully reading both
snapshots and comparing digests follows each pair, outside the timed save.
The setup sample includes the one-time encrypted history, active slot and
key. Per-save byte counts measure the file passed through atomic replacement.
Filesystem metadata, physical device write amplification and OS cache effects
require separate observation.

## Measured on 2026-12-18

The offline candidate finished faster in all 24 pairs. The
[raw samples and assembly hashes](evidence/synthetic-delta-20261218.json)
include all timed writes. The comparison used the test build's current full
store and the isolated candidate in one single-worker process on one PC.
Each had a separate temporary root and DPAPI-protected key.

| Metric | Full store | Cumulative patch |
| --- | ---: | ---: |
| First file after one new message, bytes | 11,549,395 | 110,795 |
| Last file after 80 new messages, bytes | 12,302,699 | 917,795 |
| Sum of 24 file lengths, bytes | 286,125,596 | 12,237,128 |
| Median save, ms | 59.07 | 16.84 |
| Nearest-rank P95 save, ms | 67.77 | 40.68 |
| Maximum save, ms | 70.25 | 42.83 |

The first history and active files plus key took 275.34 ms and 12,342,458
bytes. Adding that cost to the 24 candidate writes gave 24,579,586 bytes,
91.41% below the 24 full writes. Subsequent saves alone used 95.72% fewer
bytes in this fixture. The final patch grew to more than eight times the
first patch's size. These samples cover append-heavy synthetic state with
terminal receipts. They do not reproduce the actual sequence of LAN writes,
kernel-level stalls, physical power loss or multi-device delivery latency.

## Format and recovery

1. A fresh, exclusively held directory gets a private DPAPI-protected key.
   One authenticated history slot contains three immutable record arrays and
   a format marker. It contains no login identity, device secret or account
   recovery material. Its ciphertext hash is bound to each active snapshot.
   The test holds a read handle denying replacement of that history.
2. The active slot keeps a normal client header with all properties except
   those three arrays. Their exact counts and ordinal changes against history
   travel in the same encrypted transaction. Reordering or returning to the
   original value requires no chain replay. The active format's nonnumeric
   schema version causes older integer readers to fail closed.
3. Each write checks the current authenticated head, validates client state
   and checks counters, device binding, roster versions and cluster watermarks.
   The standard vault still performs DPAPI, AES-GCM with slot AAD, fresh
   nonce generation, write-through, disk flush and atomic replacement. Only
   after successful replacement does the test advance its expected head.
4. Reopening requires a matching externally held witness including generation,
   nonce, history hash and retirement state. Missing, corrupt or replayed files
   fail closed. Recovery never synthesizes an empty identity or selects the
   history as a checkpoint.
5. The test seals the most recent active state against further changes before
   exporting a complete conventional slot into another empty temporary root.
   An interrupted export can be retried using the same retired witness. It
   compares the entire reconstructed state to the latest expected digest
   and separately checks that the original synthetic source stayed intact.

## Boundaries before any live use

* The test controller holds its witness in memory across simulated reopens.
  It cannot recover that witness after host loss. A live handoff would require
  an independent trusted durable witness and a protocol for a crash between
  disk commit and witness acknowledgment. Restoring an old directory together
  with an old witness can replay the corresponding old state. No witness is
  accepted from the directory itself.
* A conventional pre-experiment copy could still boot in an older program.
  Never activate an earlier copy, reuse its credentials or run both copies.
  A real rollout would need single-owner fencing and verified retirement of
  all stale copies, including any interrupted export.
* No shared compression dictionary processes secrets and untrusted text.
  The output length still reveals growth and how many records changed.
  The private immutable history can retain superseded ciphertext or deleted
  records until disposal. A real retention policy would require safe,
  authenticated compaction before enabling this format.
* The three lists are capped at 16,384 rows each. Each synthetic snapshot
  is capped at 32 MiB of serialized plaintext and 48 MiB of encrypted file
  input. Serialization itself allocates memory before the plaintext size
  check. This test accepts only controlled generated data. There is no
  decompression or unbounded log replay. Every save still scans the lists,
  reads the prior active slot and writes the cumulative changes. A large
  reorder or extensive growth can approach a full snapshot.
