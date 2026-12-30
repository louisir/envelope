using System.Buffers;
using System.Diagnostics;
using System.Reflection;
using System.Runtime.Loader;
using System.Security.Cryptography;
using System.Text.Json;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Security;

namespace Envelope.Windows.Tests;

internal static class VaultWriteVerification
{
    private static readonly JsonSerializerOptions Web = new(JsonSerializerDefaults.Web);
    private sealed record LegacyEnvelope(int Version, string Algorithm, string Nonce, string Tag, string Ciphertext);

    private static void Require(bool valid, string reason)
    {
        if (!valid) throw new InvalidOperationException(reason);
    }

    private static async Task MustRejectAsync(Func<Task> action)
    {
        try { await action(); }
        catch (SecureStoreException) { return; }
        throw new InvalidOperationException("Expected an authenticated vault failure.");
    }

    public static async Task RunAsync()
    {
        await VerifyDiagnosticsAsync();
        VerifyScratchBuffers();
        var scratch = Directory.CreateTempSubdirectory("Envelope-WriteTest-");
        try
        {
            using var store = new WindowsSecureStore(scratch.FullName);
            var path = Path.Combine(scratch.FullName, "state-lab.vault.json");
            var large = new string('x', 16 * 1024 * 1024 + 1);
            await store.SaveStateAsync("lab", large);
            var legacyLarge = JsonSerializer.Deserialize<LegacyEnvelope>(await File.ReadAllBytesAsync(path), Web)!;
            Require(Convert.FromBase64String(legacyLarge.Ciphertext).Length == large.Length + 2,
                "large v1 ciphertext length");
            Require(await store.LoadStateAsync<string>("lab") == large, "large direct encoding round trip");
            // Exercise all padding lengths and reject malformed large ciphertext
            // through the normal authenticated reader, including after a restart.
            foreach (var extra in new[] { "a", "ab" })
            {
                await store.SaveStateAsync("lab", large + extra);
                using var restart = new WindowsSecureStore(scratch.FullName);
                Require(await restart.LoadStateAsync<string>("lab") == large + extra, "large vault padding");
            }
            var malformed = await File.ReadAllBytesAsync(path);
            Require(malformed[^2] == '"', "unexpected outer vault layout");
            malformed[^5] = (byte)'!';
            await File.WriteAllBytesAsync(path, malformed);
            await MustRejectAsync(() => store.LoadStateAsync<string>("lab"));
            await File.WriteAllBytesAsync(path, JsonSerializer.SerializeToUtf8Bytes(legacyLarge, Web));
            Require(await store.LoadStateAsync<string>("lab") == large, "large legacy escaped base64");
            Console.WriteLine("[PASS] Large vault direct encoding and legacy reader");
            var sample = "合成消息-🔒" + new string('A', 65537);
            await store.SaveStateAsync("lab", sample);
            var first = await File.ReadAllBytesAsync(path);
            var prefix = Path.Combine(scratch.FullName, ".state-lab.vault.json.");
            var keep = new[] {
                prefix + $"writer-{Environment.ProcessId}.{Guid.NewGuid():N}.tmp",
                prefix + $"writer-2147483647.unknown.tmp",
                prefix + $"{Guid.NewGuid():N}.tmp",
                Path.Combine(scratch.FullName, $".other.writer-2147483647.{Guid.NewGuid():N}.tmp"),
            };
            var orphan = prefix + $"writer-2147483647.{Guid.NewGuid():N}.tmp";
            foreach (var file in keep.Append(orphan)) File.WriteAllBytes(file, first);
            WindowsSecureStore.CollectInterruptedWrites(path);
            Require(!File.Exists(orphan) && keep.All(File.Exists) && File.ReadAllBytes(path).SequenceEqual(first),
                "interrupted write isolation");
            foreach (var file in keep) File.Delete(file);
            var decoded = JsonSerializer.Deserialize<LegacyEnvelope>(first, Web)!;
            Require(decoded.Version == 1 && decoded.Algorithm == "AES-256-GCM" &&
                Convert.FromBase64String(decoded.Nonce).Length == 12 &&
                Convert.FromBase64String(decoded.Tag).Length == 16, "v1 fields changed");
            var ciphertext = Convert.FromBase64String(decoded.Ciphertext);
            Require(first.AsSpan().IndexOf("\\u002B"u8) < 0, "ciphertext unexpectedly escaped");

            // The previous Web serializer escapes '+' in string fields.
            var legacy = JsonSerializer.SerializeToUtf8Bytes(decoded, Web);
            Require(legacy.AsSpan().IndexOf("\\u002B"u8) >= 0, "legacy fixture lacks escaped base64");
            await File.WriteAllBytesAsync(path, legacy);
            Require(await store.LoadStateAsync<string>("lab") == sample, "legacy record unreadable");
            File.Copy(path, Path.Combine(scratch.FullName, "state-other.vault.json"));
            await MustRejectAsync(() => store.LoadStateAsync<string>("other"));
            ciphertext[0] ^= 1;
            await File.WriteAllBytesAsync(path, JsonSerializer.SerializeToUtf8Bytes(
                decoded with { Ciphertext = Convert.ToBase64String(ciphertext) }, Web));
            await MustRejectAsync(() => store.LoadStateAsync<string>("lab"));
            await File.WriteAllBytesAsync(path, first);
            try
            {
                await store.SaveStateAsync("lab", "cancelled", new CancellationToken(true));
                throw new InvalidOperationException("Cancelled save unexpectedly succeeded.");
            }
            catch (OperationCanceledException) { }
            using (File.Open(path, FileMode.Open, FileAccess.Read, FileShare.Read))
                await MustRejectAsync(() => store.SaveStateAsync("lab", "locked"));
            Require((await File.ReadAllBytesAsync(path)).SequenceEqual(first) &&
                !Directory.EnumerateFiles(scratch.FullName, "*.tmp").Any(), "replace failure damaged the previous state");
            await store.SaveStateAsync("lab", sample);
            var next = JsonSerializer.Deserialize<LegacyEnvelope>(await File.ReadAllBytesAsync(path), Web)!;
            Require(next.Nonce != decoded.Nonce && await store.LoadStateAsync<string>("lab") == sample,
                "retry failed or reused a nonce");
            Console.WriteLine("[PASS] Vault v1 Base64 compatibility, authentication, cancellation, replacement failure and retry");
        }
        finally { DeleteScratch(scratch); }
        await VerifyPrivateEncodingAsync();
    }

    private static async Task VerifyDiagnosticsAsync()
    {
        var scratch = Directory.CreateTempSubdirectory("Envelope-Diagnostics-");
        try
        {
            const string marker = "D7-private-sample";
            var service = new DiagnosticLogService(scratch.FullName);
            await service.WriteAsync("warn", "storage", new Dictionary<string, object?>
            {
                ["error"] = "FormatException: " + marker, ["attempt"] = 3,
                ["nested"] = new[] { new { tag = 4, stackTrace = marker, mnemonic = marker } },
            });
            var current = scratch.GetFiles("*.jsonl").Single();
            Require(!File.ReadAllText(current.FullName).Contains(marker), "diagnostic write");
            var old = Path.Combine(scratch.FullName, "envelope-prior.jsonl");
            File.WriteAllText(old, "{\"event\":\"prior\",\"detail\":\"" + marker + "\"}\ninvalid-" + marker);
            var export = service.ExportTo(Path.Combine(scratch.FullName, "export"));
            var lines = Directory.GetFiles(export, "*.jsonl").SelectMany(File.ReadAllLines).ToArray();
            Require(!lines.Any(l => l.Contains(marker)) && lines.Any(l => l.Contains("\"attempt\":3"))
                && lines.Any(l => l.Contains("\"event\":\"prior\"")) && File.ReadAllText(old).Contains(marker),
                "diagnostic export");
        }
        finally
        {
            var output = new DirectoryInfo(Path.Combine(scratch.FullName, "export"));
            if (output.Exists)
            {
                foreach (var subdir in output.EnumerateDirectories("envelope-diagnostics-*")) DeleteScratch(subdir);
                output.Delete();
            }
            DeleteScratch(scratch);
        }
    }

    private sealed class CheckedPool : ArrayPool<byte>
    {
        public int Active { get; private set; }
        public int Rents { get; private set; }
        public override byte[] Rent(int minimumLength)
        {
            Active++;
            Rents++;
            var array = new byte[minimumLength];
            array.AsSpan().Fill(0xA5);
            return array;
        }

        public override void Return(byte[] array, bool clearArray = false)
        {
            Require(array.AsSpan().IndexOfAnyExcept((byte)0) < 0, "vault returned uncleared bytes");
            Active--;
        }
    }

    // Opt-in stress regression. Keep the initial snapshot live while the engine
    // saves and the verifier independently rereads the same authenticated slot.
    public static async Task VerifyPendingWritesAsync()
    {
        var scratch = Directory.CreateTempSubdirectory("Envelope-PendingTest-");
        try
        {
            using var vault = new WindowsSecureStore(scratch.FullName);
            var store = new SecureClientStateStore(vault);
            var initial = new WindowsClientState();
            for (var i = 0; i < 384; i++)
            {
                var body = new string((char)('A' + i % 26), 966656);
                initial.PendingEnvelopes.Add(new PendingEnvelopeRecord(i.ToString(), "peer", body, 1));
            }
            await store.SaveAsync(initial);
            using var restarted = new WindowsSecureStore(scratch.FullName);
            var reopened = new SecureClientStateStore(restarted);
            var current = await reopened.LoadAsync();
            var capacity = restarted.ClientStateCapacity(current);
            var rows = new List<VaultSaveTiming>();
            restarted.SaveTimingForVerification = rows.Add;
            for (var n = 1; n <= 5; n++)
            {
                var pending = current.PendingEnvelopes;
                pending[^1] = pending[^1] with { AttemptCount = n };
                await reopened.SaveAsync(current);
                var check = await reopened.LoadAsync();
                Require(check.PendingEnvelopes.SequenceEqual(pending), "changed pending records");
                Require(rows.Count == n && rows[^1].FileBytes <= capacity &&
                    rows[^1].PlaintextBytes > 350 * 1024 * 1024, "size or save count mismatch");
            }
            GC.KeepAlive(initial);
            Console.WriteLine($"[PASS] Pending saves={rows.Count} bytes={rows[^1].FileBytes} " +
                $"capacity={capacity} heapLimit={GC.GetGCMemoryInfo().TotalAvailableMemoryBytes} " +
                $"peakWorkingSet={Process.GetCurrentProcess().PeakWorkingSet64}");
        }
        finally { scratch.Delete(recursive: true); }
    }

    private static void VerifyScratchBuffers()
    {
        const int previousLimit = 32 * 1024 * 1024;
        const int limit = 64 * 1024 * 1024;
        foreach (var length in new[] { 1, previousLimit - 1, previousLimit, previousLimit + 1, limit - 1, limit })
            Require(WindowsSecureStore.NextClientStateBufferHint(length) == length, "unexpected vault sizing hint");
        foreach (var length in new[] { limit + 1, int.MaxValue })
            Require(WindowsSecureStore.NextClientStateBufferHint(length) == limit, "vault sizing hint exceeded cap");

        // Reuse a single string to check the sizing policy without allocating
        // hundreds of MiB in a unit test. Only the current payload matters.
        using (var vault = new WindowsSecureStore(Path.Combine(Path.GetTempPath(), "Envelope-Hint-Only")))
        {
            const int mib = 1024 * 1024;
            var state = new WindowsClientState();
            var chunk = new PendingEnvelopeRecord("id", "recipient", new string('A', mib), 1);
            state.PendingEnvelopes.AddRange(Enumerable.Repeat(chunk, 64));
            Require(vault.ClientStateCapacity(state) == vault.ClientStateBufferHint, "small payload sizing");
            state.PendingEnvelopes.Add(chunk);
            Require(vault.ClientStateCapacity(state) > (65 + 7) * mib * 4 / 3, "outer envelope sizing");
            state.PendingEnvelopes.AddRange(Enumerable.Repeat(chunk, 290));
            Require(vault.ClientStateCapacity(state) >= 472 * mib, "large retry would have to grow");
            state.PendingEnvelopes.AddRange(Enumerable.Repeat(chunk, 1800));
            Require(vault.ClientStateCapacity(state) == 512 * mib, "large save estimate must be bounded");
            state.PendingEnvelopes.Clear();
            Require(vault.ClientStateCapacity(state) == vault.ClientStateBufferHint, "stale payload sizing");
        }

        // Exact-size pool: the old cap would need a second rent and a 32 MiB
        // copy on the very last byte, independently of shared-pool rounding.
        var largePool = new CheckedPool();
        using (var large = new VaultBuffer(WindowsSecureStore.NextClientStateBufferHint(previousLimit + 1), largePool))
        {
            large.GetSpan(previousLimit).Fill(1);
            large.Advance(previousLimit);
            large.GetSpan(1)[0] = 2;
            large.Advance(1);
            Require(largePool.Rents == 1 && large.WrittenMemory.Length == previousLimit + 1,
                "repeated large save needed an extra rent");
            large.Reset(previousLimit);
            Require(large.GetSpan().IndexOfAnyExcept((byte)0) < 0, "large reset retained private data");
            large.GetSpan()[previousLimit] = 3; // Uncommitted writer byte must also be scrubbed on dispose.
        }
        Require(largePool.Active == 0, "unbalanced large vault buffer return");
        Console.WriteLine("[PASS] Vault sizing around 32 MiB, 64 MiB hint cap, single rent and full scrub");

        var pool = new CheckedPool();
        using (var buffer = new VaultBuffer(8, pool))
        {
            "test"u8.CopyTo(buffer.GetSpan(4));
            buffer.Advance(4);
            buffer.GetSpan(9).Fill(7);
            buffer.Advance(3);
            Require(buffer.WrittenMemory.Span.SequenceEqual("test\x07\x07\x07"u8), "growth changed valid bytes");
            buffer.Reset(8);
            Require(buffer.WrittenMemory.IsEmpty && buffer.GetSpan(8).IndexOfAnyExcept((byte)0) < 0,
                "in-place reset retained private data");
            buffer.GetSpan().Fill(8);
            buffer.Reset(1024);
            Require(buffer.WrittenMemory.IsEmpty && buffer.GetSpan().Length >= 1024, "resize reset failed");
            try
            {
                buffer.Advance(1025);
                throw new InvalidOperationException("invalid write accepted");
            }
            catch (ArgumentOutOfRangeException) { }
        }
        try
        {
            using var failed = new VaultBuffer(20, pool);
            failed.GetMemory().Span.Fill(3);
            throw new JsonException("simulated serialization failure before Advance");
        }
        catch (JsonException) { }
        Require(pool.Active == 0, "unbalanced vault buffer return");
        Console.WriteLine("[PASS] Vault growth, reset, bounds and full zeroization on errors");
    }

    private static async Task VerifyPrivateEncodingAsync()
    {
        var scratch = Directory.CreateTempSubdirectory("Envelope-PrivateWriteTest-");
        try
        {
            var rows = new List<VaultSaveTiming>();
            using var vault = new WindowsSecureStore(scratch.FullName) { SaveTimingForVerification = rows.Add };
            var store = new SecureClientStateStore(vault);
            var slot = SecureStateSlots.WindowsClientState;
            string PathFor(string name) => Path.Combine(scratch.FullName, $"state-{name}.vault.json");
            async Task<int> CiphertextSize(string name) =>
                Convert.FromBase64String(JsonSerializer.Deserialize<LegacyEnvelope>(
                    await File.ReadAllBytesAsync(PathFor(name)), Web)!.Ciphertext).Length;

            var state = CreateNestedState(8);
            state.Messages[2] = state.Messages[2] with
            {
                IsRead = false, AttachmentPath = "", AttachmentFileName = "附件.txt",
                AttachmentMime = "text/plain", DeliveryDetail = "0"
            };
            var legacy = JsonSerializer.SerializeToUtf8Bytes(state, Web);
            var initialHint = vault.ClientStateBufferHint;
            await vault.SaveStateAsync("other-state", state);
            _ = await vault.LoadStateAsync<WindowsClientState>("other-state");
            const string other = "非客户端 + < > & \" '";
            await vault.SaveStateAsync(slot, other);
            _ = await vault.LoadStateAsync<string>(slot);
            await MustRejectAsync(() => vault.LoadStateAsync<WindowsClientState>(slot));
            Require(rows.Count == 0 && vault.ClientStateBufferHint == initialHint &&
                await CiphertextSize("other-state") == legacy.Length &&
                await CiphertextSize(slot) == JsonSerializer.SerializeToUtf8Bytes(other, Web).Length,
                "private encoding or timing escaped its exact slot and type");
            await store.SaveAsync(state);
            var saved = await File.ReadAllBytesAsync(PathFor(slot));
            var row = rows.Single();
            Require(vault.ClientStateBufferHint == row.PlaintextBytes &&
                row.PlaintextBytes < legacy.Length && row.PlaintextBytes == row.CiphertextBytes &&
                row.CiphertextBytes == await CiphertextSize(slot) && row.FileBytes == saved.Length &&
                JsonSerializer.SerializeToUtf8Bytes(await store.LoadAsync(), Web).SequenceEqual(legacy),
                "private UTF-8 save changed client data or measured incorrect sizes");
            Require(JsonSerializer.SerializeToElement(row).EnumerateObject().All(p =>
                    p.Value.ValueKind == JsonValueKind.Number && p.Value.GetInt64() >= 0) &&
                row.TotalUs == row.PrepareUs + row.SerializeUs + row.EncryptUs + row.EncodeUs +
                    row.OpenUs + row.WriteUs + row.DrainUs + row.FlushUs + row.CloseUs + row.ReplaceUs + row.CleanupUs,
                "vault probe must contain numeric data and account for every stage");

            File.Copy(PathFor(slot), PathFor("wrong-slot"));
            await MustRejectAsync(() => vault.LoadStateAsync<WindowsClientState>("wrong-slot"));
            var bad = JsonSerializer.Deserialize<LegacyEnvelope>(saved, Web)!;
            var ciphertext = Convert.FromBase64String(bad.Ciphertext);
            ciphertext[0] ^= 1;
            await File.WriteAllBytesAsync(PathFor(slot), JsonSerializer.SerializeToUtf8Bytes(
                bad with { Ciphertext = Convert.ToBase64String(ciphertext) }, Web));
            await MustRejectAsync(() => store.LoadAsync());
            using (var restartedVault = new WindowsSecureStore(scratch.FullName))
            {
                var restartedStore = new SecureClientStateStore(restartedVault);
                await MustRejectAsync(() => restartedStore.LoadAsync());
                Require(restartedVault.ClientStateBufferHint == initialHint, "failed authentication changed hint");
                await File.WriteAllBytesAsync(PathFor(slot), saved);
                _ = await restartedStore.LoadAsync();
                Require(restartedVault.ClientStateBufferHint == row.PlaintextBytes, "restart lost client state size");
            }
            var original = state.PendingEnvelopes[0];
            state.PendingEnvelopes[0] = original with { Ha = original.Ha! with { CommitReceiptJson = null } };
            try
            {
                await store.SaveAsync(state);
                throw new InvalidOperationException("missing commit evidence accepted");
            }
            catch (InvalidDataException) { }
            state.PendingEnvelopes[0] = original;
            state.DeviceId += "-next";
            using (File.Open(PathFor(slot), FileMode.Open, FileAccess.Read, FileShare.Read))
                await MustRejectAsync(() => store.SaveAsync(state));
            try
            {
                await store.SaveAsync(state, new CancellationToken(true));
                throw new InvalidOperationException("cancelled client-state save succeeded");
            }
            catch (OperationCanceledException) { }
            Require(rows.Count == 1 && (await File.ReadAllBytesAsync(PathFor(slot))).SequenceEqual(saved) &&
                !scratch.EnumerateFiles("*.tmp").Any(), "failed save emitted success or changed previous state");
            vault.SaveTimingForVerification = _ => throw new IOException("diagnostic failure");
            await store.SaveAsync(state);
            Require((await store.LoadAsync()).DeviceId == state.DeviceId &&
                JsonSerializer.Deserialize<LegacyEnvelope>(await File.ReadAllBytesAsync(PathFor(slot)), Web)!.Nonce != bad.Nonce,
                "failed diagnostics interrupted commit or retry reused nonce");
            Console.WriteLine("[PASS] Private state UTF-8 round-trip, scoped numeric timings, evidence, tamper and retry");
        }
        finally { DeleteScratch(scratch); }
    }

    private static void DeleteScratch(DirectoryInfo scratch)
    {
        foreach (var file in scratch.EnumerateFiles()) file.Delete();
        scratch.Delete();
    }

    private static byte[] CreateSyntheticState(int count)
    {
        var state = new WindowsClientState { DeviceId = "synthetic-device", CounterNamespace = 12345 };
        state.Validate();
        var rng = new Random(72315);
        var payload = new byte[3072];
        for (var i = 0; i < count; i++)
        {
            rng.NextBytes(payload);
            var incoming = i % 2 == 0;
            state.Messages.Add(new ChatMessageRecord($"lab-envelope-{i}", "lab-peer",
                incoming ? MessageDirection.Incoming : MessageDirection.Outgoing,
                "lab-peer", "Synthetic", 1790000000000L + i, state.AllocateMessageCounter(),
                $"合成消息 {i}", Convert.ToBase64String(payload),
                incoming ? DeliveryState.Received : DeliveryState.Delivered, LogicalMessageId: $"lab:{i}"));
        }
        return JsonSerializer.SerializeToUtf8Bytes(state, Web);
    }

    // Four-device shape. Proofs are synthetic strings, not cryptographic
    // fixtures. The benchmark uses the full validating secure store.
    internal static WindowsClientState CreateNestedState(int count)
    {
        var account = new MultiDeviceAccountState { AccountKeyId = "local-account", AccountDisplayName = "合成 Alice" };
        var state = new WindowsClientState { DeviceId = "synthetic-device", CounterNamespace = 12345, MultiDeviceAccount = account };
        state.Validate();
        var random = new Random(72315);
        string Blob(int length)
        {
            var bytes = new byte[length];
            random.NextBytes(bytes);
            return Convert.ToBase64String(bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_');
        }
        static string Wire(object value) => JsonSerializer.Serialize(value, Web);
        const string special = "中文 English +/=&<tag> '\" \\ \r\n\t\0 🔐 e\u0301 \u2028 \u2029";
        for (var i = 0; i < count; i++)
        {
            var sent = i % 4 == 0;
            var mirror = i % 4 == 1;
            var logical = $"lab:{i}";
            var envelope = Blob(32);
            var payload = Blob(3072);
            var now = 1790000000000L + i;
            var proofs = new List<string>();
            account.AppliedEvents[logical] = Blob(32);
            for (var child = 0; child < (sent ? 3 : 1); child++)
            {
                var id = child == 0 ? envelope : Blob(32);
                var hash = HaOutboundState.Hash(child == 0 ? payload : Blob(3072));
                var sender = sent ? "local" : "other-device";
                var recipient = sent ? $"target-{child}" : "local";
                var resultId = Blob(24);
                var result = Wire(new { version = 2, sender_key_id = sender, recipient_key_id = recipient, envelope_id = id,
                    envelope_sha256 = hash, outcome = "delivered", reason_code = "", received_at = now.ToString(),
                    result_id = resultId, result_sequence = "1", signature = Blob(64) });
                if (!sent)
                {
                    state.RecipientResultOutbox.Add(new(sender, recipient, id, hash, HaDeliveryState.Delivered, null, now,
                        resultId, "1", result, Replicated: true, LogicalMessageId: logical, LastSentAtUnixMs: now + 10));
                    continue;
                }
                if (child != 2) proofs.Add(result);
                var operation = Blob(24);
                var deadline = now + HaOutboundState.RetentionMs;
                var receipt = Wire(new { protocol_version = 2, storage_state = "replicated", delivery_state = "pending",
                    binding = new { operation_id = operation, sender_key_id = sender, recipient_key_id = recipient,
                        envelope_id = id, envelope_sha256 = hash, not_after = deadline.ToString() },
                    proof = new { commit_index = "500", config_epoch = "1", leader_term = "2",
                        signatures = new[] { Blob(64), Blob(64) } } });
                state.PendingEnvelopes.Add(new(id, recipient, "", now,
                    RecipientContactJson: Wire(new { key_id = recipient, display_name = "测试 Peer", public_key = Blob(32) }),
                    LogicalMessageId: logical, ChildIndex: child, ChildCount: 3, DeliveryState: DeliveryState.Delivered,
                    Ha: new(operation, sender, hash, deadline, HaStorageState.Replicated, HaDeliveryState.Delivered, receipt, result),
                    RecipientAccountKeyId: child == 2 ? account.AccountKeyId : "peer"));
            }
            state.Messages.Add(new(envelope, "peer", sent || mirror ? MessageDirection.Outgoing : MessageDirection.Incoming,
                "peer", "测试 Peer", now, state.AllocateMessageCounter(), $"{special} {i}", payload,
                sent ? DeliveryState.Delivered : mirror ? DeliveryState.Sent : DeliveryState.Received,
                LogicalMessageId: logical, VerifiedRecipientResultJson: sent ? Wire(proofs) : null,
                StorageState: sent ? HaStorageState.Replicated : null, VerifiedDeliveryState: sent ? HaDeliveryState.Delivered : null));
        }
        return state;
    }

    // Invoke the same public, validating state-store API on both assemblies.
    // Both operate on the same synthetic slot and DPAPI key, one at a time.
    private sealed class Worker : IDisposable
    {
        private readonly IDisposable _vault;
        private readonly object _store;
        private readonly object _state;
        private readonly MethodInfo _save;
        private readonly MethodInfo _load;

        public Worker(Assembly assembly, string root, byte[] input)
        {
            Type Resolve(Type type) => assembly.GetType(type.FullName!, throwOnError: true)!;
            _vault = (IDisposable)Activator.CreateInstance(Resolve(typeof(WindowsSecureStore)), root)!;
            var storeType = Resolve(typeof(SecureClientStateStore));
            _store = Activator.CreateInstance(storeType, _vault)!;
            _state = JsonSerializer.Deserialize(input, Resolve(typeof(WindowsClientState)), Web)!;
            _save = storeType.GetMethod("SaveAsync")!;
            _load = storeType.GetMethod("LoadAsync")!;
        }

        public Task SaveAsync() => (Task)_save.Invoke(_store, [_state, CancellationToken.None])!;

        public async Task VerifyAsync(byte[] expected)
        {
            var task = (Task)_load.Invoke(_store, [CancellationToken.None])!;
            await task;
            var loaded = _load.ReturnType.GetProperty("Result")!.GetValue(task);
            Require(JsonSerializer.SerializeToUtf8Bytes(loaded, _state.GetType(), Web).SequenceEqual(expected),
                "cross-version read changed the full client state");
        }

        public void Dispose() => _vault.Dispose();
    }

    private sealed record Sample(int Pair, string Writer, double Milliseconds, long AllocatedBytes, long FileBytes);

    private static Assembly LoadBaseline(string baseline)
    {
        var prior = new AssemblyLoadContext("vault-baseline").LoadFromAssemblyPath(Path.GetFullPath(baseline));
        var current = typeof(WindowsSecureStore).Assembly;
        Require(prior.GetName().Name == current.GetName().Name &&
            prior.ManifestModule.ModuleVersionId != current.ManifestModule.ModuleVersionId,
            "A distinct prior Envelope.Windows.Core build is required");
        return prior;
    }

    // Opt-in only: perform one write per version with a synthetic client state
    // large enough to expose the old 32 MiB cap. No live slot or key is used.
    public static async Task VerifyLargeHintAsync(string baseline)
    {
        var prior = LoadBaseline(baseline);
        var expected = JsonSerializer.SerializeToUtf8Bytes(CreateNestedState(4800), Web);
        var scratch = Directory.CreateTempSubdirectory("Envelope-HintTest-");
        try
        {
            using var old = new Worker(prior, scratch.FullName, expected);
            await old.SaveAsync();
            var priorFileBytes = scratch.EnumerateFiles("state-*.vault.json").Single().Length;
            var rows = new List<VaultSaveTiming>();
            using var vault = new WindowsSecureStore(scratch.FullName) { SaveTimingForVerification = rows.Add };
            var store = new SecureClientStateStore(vault);
            var state = await store.LoadAsync();
            Require(JsonSerializer.SerializeToUtf8Bytes(state, Web).SequenceEqual(expected),
                "previous large client state unreadable");
            var initialHint = vault.ClientStateBufferHint;
            Require(initialHint > 32 * 1024 * 1024 && initialHint < 64 * 1024 * 1024, "large restart hint missing");
            await store.SaveAsync(state);
            var row = rows.Single();
            Require(row.PlaintextBytes < initialHint && vault.ClientStateBufferHint == row.PlaintextBytes &&
                row.FileBytes < priorFileBytes, "large v1 save did not shrink or lost the new hint");
            await old.VerifyAsync(expected);
            using var restarted = new WindowsSecureStore(scratch.FullName);
            var current = await new SecureClientStateStore(restarted).LoadAsync();
            Require(restarted.ClientStateBufferHint == row.PlaintextBytes &&
                JsonSerializer.SerializeToUtf8Bytes(current, Web).SequenceEqual(expected),
                "compacted v1 state did not survive restart");
            Console.WriteLine($"[PASS] Cross-version large state in both directions: {initialHint} -> {row.PlaintextBytes} plaintext bytes, {priorFileBytes} -> {row.FileBytes} file bytes");
        }
        finally { DeleteScratch(scratch); }
    }

    public static async Task BenchmarkAsync(string baseline, bool nestedReceipts = false, bool sameEncoding = false, int rows = 1200)
    {
        const int pairs = 24;
        var prior = LoadBaseline(baseline);
        var current = typeof(WindowsSecureStore).Assembly;
        var input = nestedReceipts ? JsonSerializer.SerializeToUtf8Bytes(CreateNestedState(rows), Web) : CreateSyntheticState(rows);
        var oldLabel = sameEncoding ? "v13" : nestedReceipts ? "v12" : "v10";
        var newLabel = sameEncoding ? "v14" : nestedReceipts ? "v13" : "v11";
        var scratch = Directory.CreateTempSubdirectory("Envelope-WriteBench-");
        try
        {
            using var old = new Worker(prior, scratch.FullName, input);
            using var candidate = new Worker(current, scratch.FullName, input);
            // Exclude only provisioning and format checks from repeated-save timing.
            await old.SaveAsync();
            await candidate.VerifyAsync(input);
            var file = scratch.EnumerateFiles("state-*.vault.json").Single().FullName;
            async Task<int> ReadCiphertextSize() => Convert.FromBase64String(
                JsonSerializer.Deserialize<LegacyEnvelope>(await File.ReadAllBytesAsync(file), Web)!.Ciphertext).Length;
            var priorBytes = await ReadCiphertextSize();
            await candidate.SaveAsync();
            await old.VerifyAsync(input);
            var currentBytes = await ReadCiphertextSize();
            if (sameEncoding) Require(currentBytes == priorBytes, "private payload changed size");
            else if (nestedReceipts) Require(currentBytes < priorBytes, "private payload did not shrink");
            var samples = new List<Sample>();
            async Task Measure(int pair, Worker worker, string name)
            {
                var before = GC.GetTotalAllocatedBytes(precise: true);
                var started = Stopwatch.GetTimestamp();
                await worker.SaveAsync();
                var elapsed = Stopwatch.GetElapsedTime(started);
                var allocated = GC.GetTotalAllocatedBytes(precise: true) - before;
                samples.Add(new(pair, name, elapsed.TotalMilliseconds, allocated, new FileInfo(file).Length));
            }
            for (var i = 0; i < pairs; i++)
            {
                if (i % 2 == 0) await Measure(i, old, oldLabel);
                await Measure(i, candidate, newLabel);
                if (i % 2 == 1) await Measure(i, old, oldLabel);
            }
            await candidate.VerifyAsync(input);
            Console.WriteLine(JsonSerializer.Serialize(new
            {
                rows, pairs, payload_bytes = 3072, plaintext_bytes = input.Length, cross_read = true,
                nested_receipts = nestedReceipts, baseline_plaintext_bytes = priorBytes, candidate_plaintext_bytes = currentBytes,
                baseline_sha256 = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(prior.Location))),
                candidate_sha256 = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(current.Location))),
                samples,
            }, Web));
        }
        finally { DeleteScratch(scratch); }
    }
}
