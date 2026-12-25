using System.Security.Cryptography;
using System.Text.Json;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Security;

namespace Envelope.Windows.Tests;

internal static partial class MultiDeviceAccountVerification
{
    // The Dart and Windows hosts share only pairing data, signed rosters and
    // ciphertext. No test generates a second copy of the other device's key.
    public static async Task RunReadInteropAsync()
    {
        var dir = Environment.GetEnvironmentVariable("ENVELOPE_READ_INTEROP");
        if (dir is null || !Path.IsPathFullyQualified(dir) || !Directory.Exists(dir) ||
            !Path.GetFileName(dir).StartsWith("read-interop-", StringComparison.Ordinal))
            throw new InvalidOperationException("Requires isolated read interop harness.");
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(120));
        async Task<JsonElement> Receive(string name)
        {
            var path = Path.Combine(dir, name);
            while (!File.Exists(path)) await Task.Delay(50, timeout.Token);
            return Element(await File.ReadAllTextAsync(path, timeout.Token));
        }
        async Task Publish(string name, object data)
        {
            var path = Path.Combine(dir, name);
            await File.WriteAllTextAsync(path + ".tmp", JsonSerializer.Serialize(data), timeout.Token);
            File.Move(path + ".tmp", path);
        }
        var native = new EnvelopeNativeClient();
        var relay = new Relay(native);
        EnvelopeClientEngine Engine(string name, Store store)
        {
            var paths = new EnvelopePaths(Path.Combine(dir, name, "profile"), Path.Combine(dir, name, "local"));
            var engine = new EnvelopeClientEngine(native, store, paths, new DiagnosticLogService(paths.Logs));
            engine.DeviceRosterLookupForVerification = relay.Lookup;
            engine.DeviceRosterPublishForVerification = relay.Publish;
            engine.DeviceEnvelopeDeliveryForVerification = (child, _) =>
            {
                Require(store.Read().PendingEnvelopes.Any(p => p.EnvelopeId == child.EnvelopeId &&
                    p.EnvelopeBase64 == child.EnvelopeBase64), "ciphertext must be durable before dispatch");
                relay.Messages.Add(child);
                return Task.FromResult(new DeliveryResult("interop", DeliveryState.Pending, "test mailbox"));
            };
            return engine;
        }
        var tcp = Environment.GetEnvironmentVariable("ENVELOPE_TCP_INTEROP") == dir;
        using var primary = tcp ? new WindowsSecureStore(Path.Combine(dir, "primary-store")) : null;
        using var secondary = tcp ? new WindowsSecureStore(Path.Combine(dir, "peer-store")) : null;
        var store = new Store { Vault = primary is null ? null : new SecureClientStateStore(primary) };
        var peerStore = new Store { Vault = secondary is null ? null : new SecureClientStateStore(secondary) };
        await using var win = Engine("win", store);
        var reads = new List<ReadSyncObservation>();
        win.ReadSyncForVerification = reads.Add;
        await using var peer = Engine("peer", peerStore);
        await win.InitializeAsync();
        await peer.InitializeAsync();
        await win.CreateMultiDeviceAccountAsync("Windows");
        await peer.CreateMultiDeviceAccountAsync("Peer");
        await win.ImportContactAsync(peer.ExportOwnContactJson());
        await peer.ImportContactAsync(win.ExportOwnContactJson());
        var initial = Element(win.State.MultiDeviceAccount!.OwnRosterJson);
        var request = await Receive("request.json");
        var approval = Element(await win.ApproveDeviceLinkAsync(request.GetRawText(), request.GetProperty("challenge").GetString()!));
        var certificate = approval.GetProperty("certificate");
        var android = certificate.GetProperty("device_contact").GetProperty("key_id").GetString()!;
        var account = win.State.MultiDeviceAccount!.AccountKeyId;
        var peerAccount = peer.State.MultiDeviceAccount!.AccountKeyId;
        var messages = new List<object>();
        var ids = new List<string>();
        for (var i = 0; i < 3; i++)
        {
            var sent = await peer.SendTextAsync(account, $"interop-{i}");
            var children = relay.Messages.Where(x => x.LogicalMessageId == sent.LogicalMessageId).ToArray();
            Require(children.Length == 2 && children[0].EnvelopeId != children[1].EnvelopeId, "two separate target envelopes");
            var copy = children.Single(x => x.RecipientKeyId == win.State.Identity!.KeyId);
            var sibling = children.Single(x => x.RecipientKeyId == android);
            var local = await win.ImportEnvelopeAsync(copy.EnvelopeBase64, peer.State.Identity!.KeyId);
            Require(!local.Duplicate && !local.Message.IsRead, "fresh message starts unread");
            ids.Add(sent.LogicalMessageId!);
            messages.Add(new { id = sibling.EnvelopeId, body = sibling.EnvelopeBase64 });
        }
        await Publish("approval.json", new {
            approval, messages, peer_key = peer.State.Identity!.KeyId,
            own = await relay.Lookup(account, false, timeout.Token),
            peer = await relay.Lookup(peerAccount, false, timeout.Token)
        });
        var reply = await Receive("read.json");
        var first = reply.GetProperty("ciphertext").GetString()!;
        bool[] ReadFlags(WindowsClientState state) =>
            ids.Select(id => state.Messages.Single(x => x.LogicalMessageId == id).IsRead).ToArray();
        store.FailWhen = s => ReadFlags(s)[0];
        await MustThrow<IOException>(() => win.ImportEnvelopeAsync(first, android));
        store.FailWhen = null;
        Require(!ReadFlags(win.State).Any(x => x) && !ReadFlags(store.Read()).Any(x => x) && reads.Count == 0,
            "failed read write rolls back without a committed observation");
        var applied = await win.ImportEnvelopeAsync(first, android);
        Require(applied.Message.IsHidden && applied.Message.EnvelopeId == reply.GetProperty("id").GetString() &&
            !applied.Duplicate && (await win.ImportEnvelopeAsync(first, android)).Duplicate &&
            ReadFlags(store.Read()).SequenceEqual([true, false, false]), "Dart read reaches only its intended message");
        Require(reads.Count == 1 && reads[0].type == "read_applied" &&
            reads[0] == (reply.GetProperty("observation").Deserialize<ReadSyncObservation>()! with { type = "read_applied" }),
            "same ID and exact read-set hash from Dart, no duplicate observation");
        Console.WriteLine("[PASS] Dart to Windows: encrypted read, write rollback, original retry, duplicate, exact message");
        var existing = win.State.PendingEnvelopes.Select(e => e.EnvelopeId).ToHashSet();
        Require(await win.MarkConversationReadAsync(peerAccount) == 2, "two unread messages remain");
        await (Task)Invoke(win, "StageMultiDeviceReadSyncCoreAsync", CancellationToken.None)!;
        var outbound = store.Read().PendingEnvelopes.Single(x => !existing.Contains(x.EnvelopeId));
        Require(outbound.RecipientKeyId == android, "read addressed to paired Android only");
        Require(reads.Count == 2 && reads[1].type == "read_sent" && reads[1].read_count == 2 &&
            reads[1].envelope_id == outbound.EnvelopeId, "only the committed outbound read is observed");
        await Publish("return.json", new { id = outbound.EnvelopeId, body = outbound.EnvelopeBase64, observation = reads[1] });
        var done = await Receive("done.json");
        Require(done.GetProperty("id").GetString() == outbound.EnvelopeId, "Dart consumed same envelope");
        if (tcp)
            await TcpExchange(win, peer, peerStore, relay, native, initial, certificate, Receive, Publish, timeout.Token);
        await win.RevokeAccountDeviceAsync(certificate.GetProperty("device_id").GetString()!);
        var latest = (await relay.Lookup(android, true, timeout.Token)).GetProperty("roster");
        Require(latest.GetProperty("root_contact").GetProperty("key_id").GetString() == account &&
            !latest.GetProperty("devices").EnumerateArray().Any(x =>
                x.GetProperty("device_contact").GetProperty("key_id").GetString() == android),
            "revoked key must resolve to the updated roster, without its certificate");
        var count = store.Read().MultiDeviceAccount!.AppliedEvents.Count;
        await MustThrow<CryptographicException>(() => win.ImportEnvelopeAsync(reply.GetProperty("withheld").GetString()!, android));
        Require(store.Read().MultiDeviceAccount!.AppliedEvents.Count == count && reads.Count == 2,
            "revoked reader cannot mutate state");
        Console.WriteLine("[PASS] Windows to Dart: stable envelope, return path verified, revoked-device read refused");
    }
}
