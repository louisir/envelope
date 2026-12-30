using System.Diagnostics;
using System.Security.Cryptography;
using System.Text.Json;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Security;

namespace Envelope.Windows.Tests;

// Run explicitly in a fresh process for each size. Use a disposable lab directory.
internal static class OfflineSizeVerification
{
    private sealed class ObservedStore(IClientStateStore inner) : IClientStateStore
    {
        public Action? AfterSave { get; set; }
        public Task<WindowsClientState> LoadAsync(CancellationToken ct = default) => inner.LoadAsync(ct);
        public Task ClearAsync(CancellationToken ct = default) => inner.ClearAsync(ct);
        public async Task SaveAsync(WindowsClientState state, CancellationToken ct = default)
        {
            await inner.SaveAsync(state, ct);
            var callback = AfterSave;
            AfterSave = null;
            callback?.Invoke();
        }
    }

    public static async Task RunAsync(int mib)
    {
        if (mib is not (12 or 64 or 256 or 1024)) throw new ArgumentOutOfRangeException(nameof(mib));
        var temp = new DirectoryInfo(Path.GetTempPath());
        if (!temp.Name.StartsWith("Envelope-D7-", StringComparison.Ordinal) ||
            new DriveInfo(temp.Root.FullName).AvailableFreeSpace < 10L * 1024 * 1024 * 1024)
            throw new InvalidOperationException("Require an isolated test directory and 10 GiB of free space.");
        var dir = Directory.CreateTempSubdirectory("stream-");
        if (dir.Parent?.FullName.TrimEnd(Path.DirectorySeparatorChar) != temp.FullName.TrimEnd(Path.DirectorySeparatorChar))
            throw new InvalidOperationException("Unexpected test path.");
        try { await VerifyAsync(dir.FullName, mib); }
        finally { dir.Delete(recursive: true); }
    }

    private static async Task VerifyAsync(string root, int mib)
    {
        var native = new EnvelopeNativeClient();
        var sender = new EnvelopePaths(Path.Combine(root, "a"), Path.Combine(root, "local-a"));
        var receiver = new EnvelopePaths(Path.Combine(root, "b"), Path.Combine(root, "local-b"));
        sender.EnsureCreated();
        receiver.EnsureCreated();
        using var a = new WindowsSecureStore(Path.Combine(root, "store-a"));
        using var b = new WindowsSecureStore(Path.Combine(root, "store-b"));
        var store = new ObservedStore(new SecureClientStateStore(a));
        await using var tx = new EnvelopeClientEngine(native, store, sender, new DiagnosticLogService(sender.Logs));
        await using var rx = new EnvelopeClientEngine(native, new SecureClientStateStore(b), receiver, new DiagnosticLogService(receiver.Logs));
        await tx.InitializeAsync();
        await rx.InitializeAsync();
        await tx.RestoreIdentityAsync("A", native.GenerateRecoveryPhrase().Value, replaceExisting: false);
        await rx.RestoreIdentityAsync("B", native.GenerateRecoveryPhrase().Value, replaceExisting: false);
        var peer = rx.State.Identity!;
        await tx.ImportContactAsync(native.ContactFromIdentity(peer.IdentityJson));
        await rx.ImportContactAsync(native.ContactFromIdentity(tx.State.Identity!.IdentityJson));
        if (mib == 12)
        {
            // Pad the base64 container, keeping the same small valid body.
            // This measures the legacy file gate, not a plaintext size limit.
            var path12 = Path.Combine(root, "legacy.envelope");
            var identity = tx.State.Identity!;
            var peerCard = native.ContactFromIdentity(peer.IdentityJson);
            ulong sequence = 0;
            foreach (var delta in new[] { -1, 0, 1 })
            {
                var text = $"Legacy test {delta}";
                var sealedText = native.EncryptOpaqueText(identity.IdentityJson, peerCard, text, ++sequence);
                var length = 12 * 1024 * 1024 + delta;
                await File.WriteAllTextAsync(path12, sealedText.EnvelopeBase64.PadRight(length));
                if (new FileInfo(path12).Length != length) throw new InvalidDataException("Invalid fixture.");
                if (delta > 0)
                {
                    try
                    {
                        await rx.OpenOfflineEnvelopeFileAsync(path12);
                        throw new InvalidOperationException("Legacy size limit missing.");
                    }
                    catch (InvalidDataException error) when (error.Message.Contains("单条离线信封超过资源上限")) { }
                }
                else
                {
                    var message = await rx.OpenOfflineEnvelopeFileAsync(path12);
                    if (message.Duplicate || message.Message.Text != text) throw new InvalidDataException("Body mismatch.");
                }
            }
            if (rx.State.Messages.Count != 2) throw new InvalidDataException("Unexpected import count.");
            Console.WriteLine(JsonSerializer.Serialize(new { mib, accepted = 2, oversized = 1 }));
            return;
        }
        var path = Path.Combine(root, "测试 文件.bin");
        await using (var output = File.Create(path))
        {
            var block = new byte[1024 * 1024];
            for (var i = 0; i < mib; i++)
            {
                RandomNumberGenerator.Fill(block);
                await output.WriteAsync(block);
            }
        }

        if (mib == 64)
        {
            // Counter reservation occurs between the manifest scan and sealing.
            bool changed = false;
            store.AfterSave = () =>
            {
                using var s = File.Open(path, FileMode.Open, FileAccess.ReadWrite);
                var value = s.ReadByte();
                s.Position = 0;
                s.WriteByte((byte)(value ^ 1));
                changed = true;
            };
            try
            {
                await tx.SealFileAsync(peer.KeyId, path);
                throw new InvalidOperationException("Source mutation incorrectly accepted.");
            }
            catch (CryptographicException error) when (changed && error.Message.Contains("SHA-256")) { }
            if (tx.State.SealedEnvelopes.Count != 0 || Directory.EnumerateFiles(sender.Sealed).Any())
                throw new InvalidOperationException("Failed seal retained output.");
        }

        static async Task<string> HashAsync(string file)
        {
            await using var input = File.OpenRead(file);
            return Convert.ToHexString(await SHA256.HashDataAsync(input));
        }

        var expected = await HashAsync(path);
        using var process = Process.GetCurrentProcess();
        var cpu = process.TotalProcessorTime;
        var timer = Stopwatch.StartNew();
        var wire = await tx.SealFileAsync(peer.KeyId, path);
        var sealMs = timer.ElapsedMilliseconds;
        if (mib == 64)
        {
            using var cts = new CancellationTokenSource();
            var attempt = rx.OpenOfflineEnvelopeFileAsync(wire, cts.Token);
            while (!attempt.IsCompleted)
            {
                if (Directory.EnumerateFiles(receiver.Received, "*.partial-*")
                    .Any(f => new FileInfo(f).Length > 0))
                {
                    cts.Cancel();
                    break;
                }
                await Task.Delay(5);
            }
            try
            {
                await attempt;
                throw new InvalidOperationException("Cancellation did not interrupt import.");
            }
            catch (OperationCanceledException) when (cts.IsCancellationRequested) { }
            if (rx.State.Messages.Count != 0 || Directory.EnumerateFiles(receiver.Received).Any())
                throw new InvalidOperationException("Interrupted import retained state.");
        }

        var start = timer.ElapsedMilliseconds;
        var opened = await rx.OpenOfflineEnvelopeFileAsync(wire);
        var openMs = timer.ElapsedMilliseconds - start;
        var received = opened.Message.AttachmentPath ?? throw new InvalidDataException("No file.");
        if (new FileInfo(received).Length != (long)mib * 1024 * 1024 ||
            await HashAsync(received) != expected || rx.State.Messages.Count != 1 ||
            Directory.EnumerateFiles(receiver.Received).Count() != 1)
            throw new InvalidDataException("Roundtrip failed.");
        process.Refresh();
        var elapsedCpu = (process.TotalProcessorTime - cpu).TotalMilliseconds;
        var peakBytes = process.PeakWorkingSet64;
        var wireBytes = new FileInfo(wire).Length;
        if (mib == 64)
        {
            var backup = Path.Combine(receiver.Backups, "keep.test");
            var other = Path.Combine(sender.PublicRoot, "keep.test");
            await File.WriteAllTextAsync(backup, "backup");
            await File.WriteAllTextAsync(other, "other");
            await rx.ClearFileCacheAsync();
            await tx.ClearFileCacheAsync();
            var actual = await new SecureClientStateStore(b).LoadAsync();
            var sourceState = await store.LoadAsync();
            if (File.Exists(received) || File.Exists(wire) || !File.Exists(path) ||
                actual.Messages.Single().AttachmentPath != null || sourceState.SealedEnvelopes.Single().FileExists ||
                await File.ReadAllTextAsync(backup) != "backup" || await File.ReadAllTextAsync(other) != "other")
                throw new InvalidDataException("Cache cleanup scope or state mismatch.");
        }
        Console.WriteLine(JsonSerializer.Serialize(new {
            mib, sealMs, openMs, sourceChangeAndCancel = mib == 64, cacheCleanup = mib == 64, sha256 = expected,
            cpuMs = elapsedCpu, peakBytes, wireBytes
        }));
    }
}
