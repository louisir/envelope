using System.Net;
using System.Reflection;
using System.Text.Json;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;

namespace Envelope.Windows.Tests;

internal static partial class MultiDeviceAccountVerification
{
    // Start each run from the same real inbox commit. The two snapshots bracket
    // signing and precede any upload, so a restart never needs to invent a proof.
    private static async Task VerifyRecipientResultBatchAsync(EnvelopeNativeClient native, WindowsClientState unsigned,
        WindowsClientState signed, HaEnvelopeBinding[] bindings, HaClusterConfig config, Relay relay, string root)
    {
        var ids = bindings.Select(binding => binding.EnvelopeId).ToArray();
        var contact = native.ContactFromIdentity(unsigned.Identity!.IdentityJson);
        HaRecipientResultDescriptor[] Results(WindowsClientState state) =>
            ids.Select(id => state.RecipientResultOutbox.Single(r => r.EnvelopeId == id)).ToArray();
        var original = Results(unsigned);
        var proofs = Results(signed);
        Require(original.All(r => r.SignedResultJson is null) && proofs.All(r => r.SignedResultJson is not null) &&
            proofs.Select(r => r with { SignedResultJson = null }).SequenceEqual(original),
            "signing must retain every field of the durable descriptor");
        foreach (var scenario in new[] { "signature-save", "partial", "signer", "cancel-sign", "reply-save", "reply-codes", "reply-yield" })
        {
            var store = new Store();
            await store.SaveAsync(unsigned);
            var seed = store.Read();
            var mixed = scenario == "partial";
            if (mixed)
            {
                // One already-signed prefix and one already-signed result inside the remaining group.
                foreach (var i in new[] { 0, 3 })
                    seed.RecipientResultOutbox[seed.RecipientResultOutbox.IndexOf(original[i])] = proofs[i];
                await store.SaveAsync(seed);
            }
            var initial = Results(seed);
            var missing = Enumerable.Range(0, 5).Where(i => initial[i].SignedResultJson is null).ToArray();
            var signing = new List<int>();
            var signatureWrites = new List<int>();
            var replies = new List<int>();
            var posts = new List<int>();
            var nonces = new HashSet<string>();
            var firstRun = true;
            using var cancel = new CancellationTokenSource();
            var entered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            var resume = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            store.FailWhen = state =>
            {
                var previous = Results(store.Read());
                var next = Results(state);
                var changed = Enumerable.Range(0, 5).Where(i => previous[i] != next[i]).ToArray();
                if (changed.Length == 0) return false;
                if (changed.Any(i => previous[i].SignedResultJson != next[i].SignedResultJson))
                {
                    signatureWrites.Add(changed.Length);
                    Require(changed.SequenceEqual(missing) && changed.All(i => previous[i].SignedResultJson is null &&
                        next[i].SignedResultJson is not null && next[i] with { SignedResultJson = null } == previous[i]),
                        "one save must contain exactly the previously unsigned descriptors");
                    return firstRun && scenario is "signature-save" or "partial";
                }
                var index = changed.Single();
                Require(posts.Count > 0 && posts[^1] == index && next[index].LastSentAtUnixMs is not null &&
                    next[index].Replicated == (scenario != "reply-codes" || index == 4) &&
                    previous[index] with { Replicated = next[index].Replicated, LastSentAtUnixMs = next[index].LastSentAtUnixMs } == next[index],
                    "every reply must persist its own retry deadline and replication status only");
                if (firstRun && scenario == "reply-save" && index == 2) return true;
                replies.Add(index);
                return false;
            };
            var proxy = DispatchProxy.Create<IEnvelopeNativeClient, HaProtocolVerification.HaNativeProxy>();
            var bridge = (HaProtocolVerification.HaNativeProxy)(object)proxy;
            bridge.OtherCalls = native;
            bridge.Dispatch = input =>
            {
                var command = Element(input);
                switch (command.GetProperty("op").GetString())
                {
                    case "verify_config": return command.GetProperty("config");
                    case "verify_status": return command.GetProperty("status");
                    case "sign_result":
                        var index = Array.IndexOf(ids, command.GetProperty("result").GetProperty("envelope_id").GetString());
                        signing.Add(index);
                        Require(index >= 0 && Results(store.Read())[index] == original[index],
                            "only a durable unsigned descriptor can be signed");
                        if (firstRun && signing.Count == 3)
                        {
                            if (scenario == "signer") throw new EnvelopeNativeException("injected native result signing failure");
                            if (scenario == "cancel-sign") cancel.Cancel();
                        }
                        break;
                }
                return native.HaV2(input);
            };
            HttpResponseMessage Reply(object body, HttpStatusCode code = HttpStatusCode.OK) =>
                new(code) { Content = new StringContent(EnvelopeHaProtocol.Serialize(body)) };
            using var http = new HttpClient(new HaProtocolVerification.TestHandler(async (request, token) =>
            {
                var uri = request.RequestUri!;
                if (uri.AbsolutePath == "/v2/cluster/config") return Reply(config);
                if (uri.AbsolutePath == "/v2/cluster/status")
                {
                    var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
                    return Reply(new HaClusterStatus(2, config.ClusterId, "1", "1", "S1", "disk", Uri.UnescapeDataString(uri.Query[7..]),
                        "leader", "normal", "S1", "1", "1", "1", true, "OK", now.ToString(), (now + 60000).ToString(), ["account-devices","ha-v2"], "offline"));
                }
                if (uri.AbsolutePath.EndsWith("/pull")) return Reply(new { protocol_version = 2, items = Array.Empty<object>() });
                if (uri.AbsolutePath.EndsWith("/status")) return Reply(new { items = Array.Empty<object>() });
                if (!uri.AbsolutePath.EndsWith("/results")) throw new InvalidOperationException("unexpected result test request");
                var wire = Element(await request.Content!.ReadAsStringAsync(token));
                var auth = wire.GetProperty("auth");
                var encoded = wire.GetProperty("body_b64").GetString()!.Replace('-', '+').Replace('_', '/');
                using var body = JsonDocument.Parse(Convert.FromBase64String(encoded.PadRight((encoded.Length + 3) / 4 * 4, '=')));
                var result = body.RootElement.GetProperty("result");
                var index = Array.IndexOf(ids, result.GetProperty("envelope_id").GetString());
                posts.Add(index);
                var durable = Results(store.Read());
                Require(index == replies.Count && durable.Take(index).All(r => r.LastSentAtUnixMs is not null) &&
                    durable.Skip(index).All(r => r.LastSentAtUnixMs is null) &&
                    (mixed && index == 0 ? durable.SequenceEqual(initial) : durable.All(r => r.SignedResultJson is not null)),
                    "prior reply and all new signatures must already be durable before the next upload");
                Require(auth.GetProperty("operation_id").GetString() == original[index].ResultId &&
                    nonces.Add(auth.GetProperty("nonce").GetString()!) &&
                    new EnvelopeHaProtocol(native).VerifyResult(result.GetRawText(), contact, bindings[index]) ==
                        EnvelopeHaProtocol.Deserialize<HaRecipientResult>(durable[index].SignedResultJson!),
                    "retries use the original result ID and stored native proof with a fresh request nonce");
                if (scenario == "reply-yield" && index == 0)
                {
                    entered.SetResult();
                    await resume.Task.WaitAsync(token);
                }
                if (scenario == "reply-codes" && index < 4)
                {
                    if (index == 0) return Reply(new { protocol_version = 2, status = "staged_single" });
                    var code = index switch { 1 => "ID_CONFLICT", 2 => "EXPIRED", _ => "INVALID_TRANSITION" };
                    return Reply(new { code }, HttpStatusCode.Conflict);
                }
                return Reply(new { protocol_version = 2, status = "replicated", commit_index = "2" });
            }));
            var paths = new EnvelopePaths(Path.Combine(root, scenario, "profile"), Path.Combine(root, scenario, "local"));
            EnvelopeClientEngine Open() => new(proxy, store, paths, new DiagnosticLogService(paths.Logs),
                null, new("admin", ["https://relay.test/"], config.ClusterId), http)
            {
                DeviceRosterLookupForVerification = relay.Lookup,
                DeviceEnvelopeDeliveryForVerification = (_, _) => Task.FromResult(new DeliveryResult("offline", DeliveryState.Pending, "test")),
            };
            await using (var first = Open())
            {
                await first.InitializeAsync();
                if (scenario == "reply-yield")
                {
                    var sync = first.SynchronizeAutomaticallyAsync();
                    await entered.Task.WaitAsync(TimeSpan.FromSeconds(5));
                    var send = first.SendTextAsync(first.State.Contacts.Single().KeyId, "queued during result upload");
                    resume.SetResult();
                    var partial = await sync;
                    await send;
                    Require(partial is { YieldedForSend: true, Acknowledged: 1 },
                        "a queued send waits for the in-flight reply save and preempts the next upload");
                }
                else if (scenario == "signer") await MustThrow<EnvelopeNativeException>(() => first.SynchronizeAsync());
                else if (scenario == "cancel-sign") await MustThrow<OperationCanceledException>(() => first.SynchronizeAsync(cancel.Token));
                else await MustThrow<IOException>(() => first.SynchronizeAsync());
                var disk = Results(store.Read());
                Require(Results(first.State).SequenceEqual(disk), "failed save must also restore in-memory descriptors");
                if (scenario is "signature-save" or "partial" or "signer" or "cancel-sign")
                {
                    var prefix = mixed ? 1 : 0;
                    Require(posts.Count == prefix && replies.Count == prefix && disk.Skip(prefix).SequenceEqual(initial.Skip(prefix)) &&
                        (!mixed || disk[0].Replicated && disk[0].SignedResultJson == initial[0].SignedResultJson) &&
                        (scenario is "signer" or "cancel-sign"
                            ? signatureWrites.Count == 0 && signing.SequenceEqual([0, 1, 2])
                            : signatureWrites.SequenceEqual([missing.Length]) && signing.SequenceEqual(missing)),
                        "a failed signature group cannot leak a partial save or any newly signed request: " + scenario);
                }
                else
                {
                    var saved = scenario switch { "reply-save" => 2, "reply-yield" => 1, _ => 5 };
                    Require(signing.SequenceEqual(missing) && signatureWrites.SequenceEqual([5]) &&
                        posts.Count == (scenario == "reply-save" ? 3 : saved) && replies.Count == saved &&
                        disk.All(r => r.SignedResultJson is not null) && disk.Take(saved).All(r => r.LastSentAtUnixMs is not null) &&
                        disk.Skip(saved).All(r => r.LastSentAtUnixMs is null && !r.Replicated),
                        "a failed reply write or yield preserves the signed suffix and the committed prefix");
                }
            }
            firstRun = false;
            signatureWrites.Clear();
            signing.Clear();
            var before = Results(store.Read());
            var remaining = before.Count(r => r.LastSentAtUnixMs is null);
            await using var restarted = Open();
            await restarted.InitializeAsync();
            var drained = await restarted.SynchronizeAsync();
            var after = Results(store.Read());
            var toSign = Enumerable.Range(0, 5).Where(i => before[i].SignedResultJson is null).ToArray();
            Require(drained.Acknowledged == remaining && signing.SequenceEqual(toSign) &&
                (toSign.Length == 0 ? signatureWrites.Count == 0 : signatureWrites.SequenceEqual([toSign.Length])) &&
                replies.SequenceEqual([0, 1, 2, 3, 4]) && posts.SequenceEqual(scenario == "reply-save" ? [0, 1, 2, 2, 3, 4] : [0, 1, 2, 3, 4]) &&
                after.Select((r, i) => r.LastSentAtUnixMs is not null && r.Replicated == (scenario != "reply-codes" || i == 4) &&
                    (before[i].SignedResultJson is null || before[i].SignedResultJson == r.SignedResultJson)).All(ok => ok),
                "restart preserves signed bytes, committed replies, retry deadlines and request order: " + scenario);
        }
        Console.WriteLine("[PASS] Atomic native result signatures, cancellation, mixed retries, durable reply codes, yield and restart");
    }
}
