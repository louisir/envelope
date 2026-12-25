using System.Diagnostics;
using System.Security.Cryptography;
using System.Text.Json;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Security;

namespace Envelope.Windows.Tests;

// No input paths, live switches, credentials or network. Every root is a
// disposable directory. The caller retains the current witness in memory.
internal static class LabDeltaVerification
{
    private sealed class Scratch : IDisposable
    {
        public DirectoryInfo Root { get; } = Directory.CreateTempSubdirectory("Envelope-SyntheticDelta-");
        public void Dispose()
        {
            foreach (var file in Root.EnumerateFiles()) file.Delete();
            Root.Delete();
        }
    }

    private static readonly JsonSerializerOptions Web = new(JsonSerializerDefaults.Web);
    private static WindowsClientState Seed(int messages)
    {
        var state = VaultWriteVerification.CreateNestedState(messages);
        state.Identity = new("synthetic-device-private", "device", "实验", 100);
        state.MultiDeviceAccount!.RosterVersions.Add("peer", 3);
        state.MultiDeviceAccount.PeerRosters.Add("peer", "synthetic-revocations-3");
        state.MultiDeviceAccount.ContactTombstones.Add("removed", new("removed", "Gone", "synthetic-contact"));
        state.PendingDeviceLink = new("synthetic-link", "pending", "linked");
        state.PendingAccountRecovery = new("local-account", "device", state.Identity, "roster", "3", "operation");
        state.HaClusterWatermarks.Add(new("lab", "1", "2", "5"));
        state.HaDeliveryPollCursor = "a";
        state.HaMailboxCursor = "b";
        state.ReceivedCounters.Add(new("peer", 2));
        state.ReceivedCounterArchive.Add(new("device", "peer", 1));
        state.RetiredCounterNamespaces.Add(7654);
        return state;
    }

    private static byte[] Digest(WindowsClientState state)
    {
        var bytes = JsonSerializer.SerializeToUtf8Bytes(state, Web);
        try { return SHA256.HashData(bytes); }
        finally { CryptographicOperations.ZeroMemory(bytes); }
    }

    private static void Require(bool result)
    {
        if (!result) throw new InvalidOperationException("Synthetic delta verification failed.");
    }

    private static async Task Reject<T>(Func<Task> action) where T : Exception
    {
        try { await action(); }
        catch (T) { return; }
        throw new InvalidOperationException("Expected rejection: " + typeof(T).Name);
    }

    internal static async Task VerifyAsync()
    {
        using var original = new Scratch();
        using var source = new WindowsSecureStore(original.Root.FullName);
        var legacy = new SecureClientStateStore(source);
        await legacy.SaveAsync(Seed(16));
        var seed = await legacy.LoadAsync();
        var originalDigest = Digest(seed);
        using var scratch = new Scratch();
        var root = scratch.Root;
        var history = Path.Combine(root.FullName, $"state-{LabDeltaStore.History}.vault.json");
        LabDeltaStore.Witness first, latest, retired;
        byte[] firstBytes, latestBytes, expected;
        string path;
        using (var branch = await LabDeltaStore.CreateAsync(root, seed))
        {
            path = branch.ActivePath;
            first = branch.Current;
            firstBytes = await File.ReadAllBytesAsync(path);
            Require(Digest(await branch.LoadAsync()).SequenceEqual(originalDigest));
            await Reject<InvalidDataException>(() => LabDeltaStore.CreateAsync(root, seed));
            await Reject<IOException>(() => LabDeltaStore.OpenAsync(root, first));
            using var reader = new WindowsSecureStore(root.FullName);
            await Reject<SecureStoreException>(() => new SecureClientStateStore(reader).LoadAsync());
            var baseline = await reader.LoadStateAsync<JsonElement>(LabDeltaStore.History);
            Require(baseline.EnumerateObject().Select(property => property.Name)
                .Order().SequenceEqual(["messages", "pending", "results", "schemaVersion"]));
            var state = await branch.LoadAsync();
            state.AllocateMessageCounter();
            state.HaClusterWatermarks[0] = new("lab", "1", "3", "6");
            state.HaDeliveryPollCursor = "new";
            state.HaMailboxCursor = null;
            state.MultiDeviceAccount!.RosterVersions["peer"] = 4;
            state.MultiDeviceAccount.PeerRosters["peer"] = "synthetic-revocations-4";
            state.MultiDeviceAccount.AppliedEvents["new"] = "digest";
            state.Messages.Reverse();
            state.Messages.RemoveAt(0);
            state.Messages.Add(state.Messages[0] with { EnvelopeId = "repeat", LogicalMessageId = "new" });
            state.Messages.Add(state.Messages[0] with { EnvelopeId = "another", LogicalMessageId = "newer" });
            var child = state.PendingEnvelopes[1];
            state.PendingEnvelopes[1] = child with { Ha = child.Ha! with { RecipientResultJson = "changed-proof" } };
            state.RecipientResultOutbox.RemoveAt(0);
            state.RecipientResultOutbox[0] = state.RecipientResultOutbox[0] with { Replicated = false, LastSentAtUnixMs = null };
            await branch.SaveAsync(state);
            latest = branch.Current;
            latestBytes = await File.ReadAllBytesAsync(path);
            expected = Digest(state);
            Require(Digest(await branch.LoadAsync()).SequenceEqual(expected) && latest != first);

            await Reject<InvalidDataException>(() => branch.SaveAsync(seed));
            var stale = await branch.LoadAsync();
            stale.MultiDeviceAccount!.RosterVersions["peer"] = 2;
            await Reject<InvalidDataException>(() => branch.SaveAsync(stale));
            stale = await branch.LoadAsync();
            stale.HaClusterWatermarks[0] = new("lab", "1", "2", "6");
            await Reject<InvalidDataException>(() => branch.SaveAsync(stale));
            stale = await branch.LoadAsync();
            stale.PendingEnvelopes[0] = child with { Ha = child.Ha! with { CommitReceiptJson = null } };
            await Reject<InvalidDataException>(() => branch.SaveAsync(stale));
            stale = await branch.LoadAsync();
            stale.Messages.AddRange(Enumerable.Repeat(stale.Messages[0], 16_384));
            await Reject<InvalidDataException>(() => branch.SaveAsync(stale));
            state.Messages.Clear();
            await Reject<OperationCanceledException>(() => branch.SaveAsync(state, new CancellationToken(true)));
            using (File.Open(path, FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                await Reject<SecureStoreException>(() => branch.SaveAsync(state));
                await Reject<SecureStoreException>(() => branch.RetireForExportAsync());
            }
            Require(latest == branch.Current && latestBytes.SequenceEqual(await File.ReadAllBytesAsync(path)) &&
                !root.EnumerateFiles("*.tmp").Any() && Digest(await branch.LoadAsync()).SequenceEqual(expected));
        }

        await Reject<InvalidDataException>(() => LabDeltaStore.OpenAsync(root, first));
        await File.WriteAllBytesAsync(path, firstBytes);
        await Reject<InvalidDataException>(() => LabDeltaStore.OpenAsync(root, latest));
        var damaged = latestBytes.ToArray();
        damaged[damaged.Length / 2] ^= 1;
        await File.WriteAllBytesAsync(path, damaged);
        await Reject<SecureStoreException>(() => LabDeltaStore.OpenAsync(root, latest));
        File.Move(path, path + ".missing");
        await Reject<FileNotFoundException>(() => LabDeltaStore.OpenAsync(root, latest));
        await File.WriteAllBytesAsync(path, latestBytes);
        File.Move(history, history + ".missing");
        await Reject<FileNotFoundException>(() => LabDeltaStore.OpenAsync(root, latest));
        await File.WriteAllBytesAsync(history, latestBytes);
        // Swapping slots fails AES-GCM authentication before the witness check.
        await Reject<SecureStoreException>(() => LabDeltaStore.OpenAsync(root, latest));
        File.Move(history + ".missing", history, overwrite: true);
        await Reject<InvalidDataException>(() => LabDeltaStore.OpenAsync(root, latest with { BaselineHash = "wrong" }));

        using (var resumed = await LabDeltaStore.OpenAsync(root, latest))
        {
            Require(Digest(await resumed.LoadAsync()).SequenceEqual(expected));
            Require(Digest(await resumed.RetireForExportAsync()).SequenceEqual(expected));
            retired = resumed.Current;
            await Reject<InvalidDataException>(() => resumed.LoadAsync());
            await Reject<InvalidDataException>(() => resumed.SaveAsync(seed));
        }
        await Reject<InvalidDataException>(() => LabDeltaStore.OpenAsync(root, latest));
        using var retry = await LabDeltaStore.OpenAsync(root, retired);
        await Reject<InvalidDataException>(() => retry.LoadAsync());
        using var output = new Scratch();
        using var target = new WindowsSecureStore(output.Root.FullName);
        var export = new SecureClientStateStore(target);
        await export.SaveAsync(await retry.RetireForExportAsync());
        Require(Digest(await export.LoadAsync()).SequenceEqual(expected) &&
            Digest(await legacy.LoadAsync()).SequenceEqual(originalDigest) && retry.Current == retired);
        Console.WriteLine("[PASS] Synthetic delta, full metadata, stale head, tampering, interrupted writes and retired export");
    }

    private sealed record Sample(int Added, string Writer, long Bytes, double Milliseconds);

    internal static async Task BenchmarkAsync()
    {
        const int rows = 1200, additions = 80, pairs = 24;
        using var fullRoot = new Scratch();
        using var branchRoot = new Scratch();
        using var vault = new WindowsSecureStore(fullRoot.Root.FullName);
        var full = new SecureClientStateStore(vault);
        var all = Seed(rows + additions);
        await full.SaveAsync(Seed(rows));
        var state = await full.LoadAsync();
        var file = fullRoot.Root.EnumerateFiles("state-*.vault.json").Single().FullName;
        var samples = new List<Sample>();
        LabDeltaStore.Witness final;
        long setupBytes;
        var setup = Stopwatch.GetTimestamp();
        double setupMs;
        using (var branch = await LabDeltaStore.CreateAsync(branchRoot.Root, state))
        {
            setupMs = Stopwatch.GetElapsedTime(setup).TotalMilliseconds;
            setupBytes = branchRoot.Root.EnumerateFiles().Sum(entry => entry.Length);
            Require(Digest(await branch.LoadAsync()).SequenceEqual(Digest(state)));
            async Task Measure(bool delta)
            {
                var started = Stopwatch.GetTimestamp();
                if (delta) await branch.SaveAsync(state);
                else await full.SaveAsync(state);
                var elapsed = Stopwatch.GetElapsedTime(started).TotalMilliseconds;
                samples.Add(new(state.Messages.Count - rows, delta ? "delta" : "full",
                    new FileInfo(delta ? branch.ActivePath : file).Length, elapsed));
            }
            for (var pair = 0; pair < pairs; pair++)
            {
                var count = rows + 1 + pair * (additions - 1) / (pairs - 1);
                while (state.Messages.Count < count)
                {
                    var message = all.Messages[state.Messages.Count];
                    var logical = message.LogicalMessageId!;
                    Require(state.AllocateMessageCounter() == message.MessageCounter);
                    state.Messages.Add(message);
                    state.PendingEnvelopes.AddRange(all.PendingEnvelopes.Where(child => child.LogicalMessageId == logical));
                    state.RecipientResultOutbox.AddRange(all.RecipientResultOutbox.Where(item => item.LogicalMessageId == logical));
                    state.MultiDeviceAccount!.AppliedEvents[logical] = all.MultiDeviceAccount!.AppliedEvents[logical];
                }
                if (pair % 2 == 0) await Measure(false);
                await Measure(true);
                if (pair % 2 == 1) await Measure(false);
                var expected = Digest(state);
                Require(Digest(await branch.LoadAsync()).SequenceEqual(expected) &&
                    Digest(await full.LoadAsync()).SequenceEqual(expected));
            }
            final = branch.Current;
        }
        using var reopened = await LabDeltaStore.OpenAsync(branchRoot.Root, final);
        Require(Digest(await reopened.LoadAsync()).SequenceEqual(Digest(all)));
        Console.WriteLine(JsonSerializer.Serialize(new
        {
            rows, additions, pairs, setupBytes, setupMs, crossChecked = true,
            coreSha256 = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(typeof(WindowsSecureStore).Assembly.Location))),
            testsSha256 = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(typeof(LabDeltaStore).Assembly.Location))),
            samples,
        }, Web));
    }
}
