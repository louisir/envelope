using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Security;

namespace Envelope.Windows.Tests;

internal static class PortableRecoveryVerification
{
    private static void Check(bool ok, string label)
    {
        if (!ok) throw new InvalidOperationException(label);
    }

    public static async Task RunAsync()
    {
        // Public zero-entropy test vector, isolated and never registered.
        var phrase = string.Join(" ", Enumerable.Repeat("abandon", 23).Append("art"));
        var directory = Directory.CreateTempSubdirectory("Envelope-Portable-");
        var root = directory.FullName;
        var paths = new EnvelopePaths(Path.Combine(root, "profile"), Path.Combine(root, "local"));
        paths.EnsureCreated();
        var native = new EnvelopeNativeClient();
        using var vault = new WindowsSecureStore(Path.Combine(root, "vault"));
        var store = new SecureClientStateStore(vault);
        await using var engine = new EnvelopeClientEngine(native, store, paths, new DiagnosticLogService(paths.Logs));
        await engine.InitializeAsync();
        await engine.RestoreIdentityAsync("Portable", phrase, replaceExisting: false);
        var own = engine.State.Identity!.KeyId;
        var peer = native.RecoverIdentity("Peer", native.GenerateRecoveryPhrase());
        await engine.ImportHumanVerifiedContactAsync(native.ContactFromIdentity(peer.IdentityJson), "备注-17");
        await engine.UpdateSettingsAsync(engine.State.Settings with { AutoBackupIntervalHours = 12, AutoBackupRetentionCount = 3 });
        var v1 = await File.ReadAllTextAsync(await engine.ExportLocalBackupAsync(phrase));
        var v2 = await File.ReadAllTextAsync(await engine.ExportLocalBackupAsync());
        var export = Directory.CreateDirectory(Path.Combine(root, "exchange")).FullName;
        foreach (var (value, version) in new[] { (v1, 1), (v2, 2) })
        {
            var data = JsonNode.Parse(value)!.AsObject();
            Check(data["version"]!.GetValue<int>() == version, "format");
            var good = Path.Combine(export, $"v{version}.json");
            var unknown = Path.Combine(export, $"unknown-{version}.json");
            await File.WriteAllTextAsync(good, value);
            data["version"] = 999;
            await File.WriteAllTextAsync(unknown, data.ToJsonString());
            await engine.ClearIdentityAsync();
            var rejected = false;
            try { await engine.RestoreLocalBackupAsync(phrase, unknown); }
            catch (Exception e) when (e is EnvelopeNativeException or InvalidDataException) { rejected = true; }
            Check(rejected && engine.State.Identity == null && engine.State.Contacts.Count == 0 &&
                (await store.LoadAsync()).Identity == null, "unknown version must not commit");
            await engine.RestoreLocalBackupAsync(phrase, good);
            var state = await store.LoadAsync();
            Check(state.Identity?.KeyId == own && state.Contacts.Single().KeyId == peer.KeyId &&
                state.Contacts.Single().Remark == "备注-17" && state.Contacts.Single().HumanVerified &&
                state.Settings.AutoBackupIntervalHours == 12 && state.Settings.AutoBackupRetentionCount == 3, "restore fields");
            Console.WriteLine($"[PASS] v{version} after unknown version, SHA256 {Convert.ToHexString(SHA256.HashData(await File.ReadAllBytesAsync(good)))}");
        }
        var unrelated = Path.Combine(paths.Backups, "user-note.txt");
        await File.WriteAllTextAsync(unrelated, "keep");
        for (var i = 0; i < 5; i++) await engine.ExportLocalBackupAsync();
        Check(Directory.EnumerateFiles(paths.Backups, "envelope-local-backup-*.json").Count() == 3 &&
            await File.ReadAllTextAsync(unrelated) == "keep", "retention scope");
        await File.WriteAllTextAsync(Path.Combine(export,"expected.json"), JsonSerializer.Serialize(new { own, peer = peer.KeyId }));
        await engine.ClearIdentityAsync();
        Console.WriteLine("[PASS] Windows retention and unrelated file");
        Console.WriteLine($"Exchange={export}");
    }
}
