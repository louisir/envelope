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
    private static async Task VerifyBatchInboxAsync(EnvelopeNativeClient native, EnvelopeClientEngine sender,
        EnvelopeClientEngine receiver, Store original, Relay relay, string root, EnvelopeClientEngine senderPrimary)
    {
        var senderId = sender.State.Identity!.KeyId;
        var actor = receiver.State.Identity!.KeyId;
        var actorContact = native.ContactFromIdentity(receiver.State.Identity.IdentityJson);
        var peer = Element(receiver.ExportOwnContactJson());
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var config = new HaClusterConfig(2, "inbox-batch", "1", "1",
            [new("S1", "https://relay.test/", "key", "disk")], ["S1", "S2", "Q"],
            (now - 1000).ToString(), (now + 60000).ToString(), "offline");
        // Seal with the real linked device. Only the HA node and transport are fixtures.
        var counter = 2000UL;
        foreach (var test in new[]
        {
            "five", "six", "twenty-one", "automatic-tail", "write-failure", "invalid-member", "unknown-device", "busy", "yield", "cancel",
            "http-full", "http-short", "http-advance", "http-revoked", "http-retry", "http-switch",
            "http-cancel", "http-write-failure", "http-yield", "http-busy",
            "http-first-retry", "http-stale-limit", "http-stale-upgrade",
            "http-first-limit", "http-first-upgrade", "http-last-limit", "http-last-upgrade",
            "http-invalid-limit", "http-invalid-upgrade", "http-invalid-leader", "http-dual-failure",
        })
        {
            var transport = test.StartsWith("http-", StringComparison.Ordinal);
            var scenario = test == "http-revoked" ? "unknown-device" : transport ? test[5..] : test;
            var testConfig = scenario is "switch" or "invalid-leader" ? config with
            {
                BusinessNodes = [.. config.BusinessNodes, new("S2", "https://standby.test/", "second", "disk-2")],
            } : config;
            var store = new Store();
            var initial = original.Read();
            var prior = initial.RecipientResultOutbox.Single();
            Require(prior.SignedResultJson is not null, "the seed message has already been signed");
            initial.RecipientResultOutbox[0] = prior with { Replicated = true };
            await store.SaveAsync(initial);
            var size = scenario switch { "twenty-one" or "automatic-tail" => 21, "short" => 4, "yield" when transport => 5, "yield" or "six" => 6, _ => 5 };
            var page = Enumerable.Range(1, size).Select(index =>
            {
                var invalid = scenario == "invalid-member" && index == 3;
                var rejected = invalid || scenario == "unknown-device";
                var text = $"inbox-{test}-{index}";
                var sealedEvent = Seal(native, sender, receiver, text, "chat_text",
                    new { text, peer_account_contact = peer }, ++counter,
                    conversationOverride: invalid ? "grp-unauthorized" : null);
                var opaque = sealedEvent.GetProperty("envelope_b64").GetString()!;
                var binding = new HaEnvelopeBinding(Guid.NewGuid().ToString("N"), senderId, actor,
                    sealedEvent.GetProperty("envelope_id").GetString()!, HaOutboundState.Hash(opaque), (now + 60000).ToString());
                return new { binding, opaque, text, counter, rejected };
            }).ToArray();
            var items = page.ToDictionary(member => member.binding.EnvelopeId);
            var valid = page.Count(member => !member.rejected);
            var lookups = 0;
            var receipts = new List<string>();
            var signed = new List<string>();
            var uploaded = new List<string>();
            WindowsClientState? beforeSigning = null;
            WindowsClientState? beforeUpload = null;
            var signingStart = 0;
            var writes = new List<int>();
            var notices = new List<(int Memory, int Disk)>();
            var fail = scenario == "write-failure";
            var busy = scenario == "busy";
            using var cancellation = new CancellationTokenSource();
            var blocked = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            var release = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            int Count(WindowsClientState state) => state.Messages.Count(m => items.ContainsKey(m.EnvelopeId));
            bool Intact(WindowsClientState state, HaRecipientResultDescriptor descriptor)
            {
                var member = items[descriptor.EnvelopeId];
                if (descriptor.SenderKeyId != senderId || descriptor.RecipientKeyId != actor ||
                    descriptor.EnvelopeSha256 != member.binding.EnvelopeSha256) return false;
                if (member.rejected || busy)
                    return descriptor.Outcome == (busy ? HaDeliveryState.Deferred : HaDeliveryState.Rejected) && !descriptor.BusinessApplied &&
                        (!busy || state.DeferredMailboxEnvelopes.Any(d => d.EnvelopeId == descriptor.EnvelopeId && d.EnvelopeBase64 == member.opaque)) &&
                        state.Messages.All(m => m.EnvelopeId != descriptor.EnvelopeId) &&
                        !state.ReceivedCounters.Contains(new(senderId, member.counter)) &&
                        !state.ReceivedCounterArchive.Contains(new(actor, senderId, member.counter));
                return descriptor is { BusinessApplied: true, Outcome: HaDeliveryState.Delivered, LogicalMessageId: { } id } &&
                    state.Messages.Count(m => m.EnvelopeId == descriptor.EnvelopeId && m.Text == member.text &&
                        m.LogicalMessageId == id && !m.IsHidden && m.Direction == MessageDirection.Incoming) == 1 &&
                    state.MultiDeviceAccount!.AppliedEvents.ContainsKey(id) &&
                    state.ReceivedCounters.Contains(new(senderId, member.counter)) &&
                    state.ReceivedCounterArchive.Contains(new(actor, senderId, member.counter));
            }
            RosterHttpProbe? probe = transport ? new(test[5..], actor, sender, senderPrimary, native, relay, initial) : null;
            store.FailWhen = state =>
            {
                var count = Count(state);
                if (count == 0 || signed.Count != 0 || scenario == "busy") return false;
                probe?.BeforeBusinessWrite(size);
                writes.Add(count);
                var staged = state.RecipientResultOutbox.Where(r => items.ContainsKey(r.EnvelopeId)).ToArray();
                Require(staged.Count(r => r.BusinessApplied) == count && staged.All(r => Intact(state, r) &&
                    !r.Replicated && r.SignedResultJson is null), "the business write includes every binding and replay counter");
                return fail;
            };
            var proxy = transport
                ? DispatchProxy.Create<IEnvelopeNativeClient, RosterNativeObserver>()
                : DispatchProxy.Create<IEnvelopeNativeClient, HaProtocolVerification.HaNativeProxy>();
            if (proxy is RosterNativeObserver observer)
            {
                observer.OnVerified = roster => probe!.Verified(roster);
                observer.OnRejected = roster => probe!.Rejected(roster);
            }
            var bridge = (HaProtocolVerification.HaNativeProxy)(object)proxy;
            bridge.OtherCalls = native;
            bridge.Dispatch = input =>
            {
                var command = Element(input);
                switch (command.GetProperty("op").GetString())
                {
                    case "verify_config": return command.GetProperty("config");
                    case "verify_status": return command.GetProperty("status");
                    case "verify_receipt":
                        receipts.Add(command.GetProperty("binding").GetProperty("envelope_id").GetString()!);
                        return command.GetProperty("receipt");
                    case "sign_result":
                        var id = command.GetProperty("result").GetProperty("envelope_id").GetString()!;
                        signed.Add(id);
                        var disk = store.Read();
                        if (signed.Count == 1 && scenario is "five" or "twenty-one")
                        {
                            beforeSigning = disk;
                            signingStart = store.Saves;
                        }
                        Require(Intact(disk, disk.RecipientResultOutbox.Single(r => r.EnvelopeId == id)),
                            "business state must be durable before the native signer is invoked");
                        break;
                }
                return native.HaV2(input);
            };
            HttpResponseMessage Reply(object body) => new(HttpStatusCode.OK) { Content = new StringContent(EnvelopeHaProtocol.Serialize(body)) };
            using var http = new HttpClient(new HaProtocolVerification.TestHandler(async (request, token) =>
            {
                var uri = request.RequestUri!;
                if (uri.AbsolutePath == "/v2/accounts/devices/lookup" && probe is not null)
                    return await probe.RespondAsync(request, token, cancellation, blocked, release, busy);
                if (uri.AbsolutePath == "/v2/cluster/config") return Reply(testConfig);
                if (uri.AbsolutePath == "/v2/cluster/status" && probe is not null)
                    return Reply(probe.Status(testConfig, uri, now));
                if (uri.AbsolutePath == "/v2/cluster/status")
                    return Reply(new HaClusterStatus(2, config.ClusterId, "1", "1", "S1", "disk", Uri.UnescapeDataString(uri.Query[7..]),
                        "leader", "normal", "S1", "1", "1", "1", true, "OK", now.ToString(), (now + 60000).ToString(), ["account-devices","ha-v2"], "offline"));
                if (uri.AbsolutePath.EndsWith("/pull") && scenario == "busy" && !busy)
                    return Reply(new { protocol_version = 2, items = Array.Empty<object>() });
                if (uri.AbsolutePath.EndsWith("/pull"))
                    return Reply(new { protocol_version = 2, items = page.Select(m => new
                        { m.binding, envelope_b64 = m.opaque, receipt = new { } }).ToArray() });
                if (uri.AbsolutePath.EndsWith("/results"))
                {
                    var encoded = Element(await request.Content!.ReadAsStringAsync(token)).GetProperty("body_b64")
                        .GetString()!.Replace('-', '+').Replace('_', '/');
                    using var body = JsonDocument.Parse(Convert.FromBase64String(encoded.PadRight((encoded.Length + 3) / 4 * 4, '=')));
                    var result = body.RootElement.GetProperty("result");
                    var id = result.GetProperty("envelope_id").GetString()!;
                    uploaded.Add(id);
                    var verified = new EnvelopeHaProtocol(native).VerifyResult(result.GetRawText(), actorContact, items[id].binding);
                    var disk = store.Read();
                    var descriptor = disk.RecipientResultOutbox.Single(r => r.EnvelopeId == id);
                    if (scenario is "five" or "twenty-one")
                    {
                        beforeUpload ??= disk;
                        var groupEnd = uploaded.Count <= 20 ? Math.Min(20, size) : size;
                        var records = disk.RecipientResultOutbox.Where(r => items.ContainsKey(r.EnvelopeId)).ToArray();
                        Require(records.Length == size && records.Take(groupEnd).All(r => r.SignedResultJson is not null) &&
                            records.Skip(groupEnd).All(r => r.SignedResultJson is null) &&
                            records.Take(uploaded.Count - 1).All(r => r.Replicated && r.LastSentAtUnixMs is not null) &&
                            records.Skip(uploaded.Count - 1).All(r => !r.Replicated && r.LastSentAtUnixMs is null) &&
                            records[uploaded.Count - 1].EnvelopeId == id &&
                            store.Saves == signingStart + uploaded.Count + (uploaded.Count > 20 ? 1 : 0),
                            "exactly one signature write before a group, then one durable reply before each next request");
                    }
                    Require(Intact(disk, descriptor) && descriptor.SignedResultJson is { } json &&
                        EnvelopeHaProtocol.Deserialize<HaRecipientResult>(json) == verified &&
                        verified.Outcome == (busy ? "deferred" : items[id].rejected ? "rejected" : "delivered"),
                        "each uploaded signature must match the durable result and its own envelope");
                    return Reply(new { protocol_version = 2, status = "replicated", commit_index = "2" });
                }
                if (uri.AbsolutePath.EndsWith("/status")) return Reply(new { items = Array.Empty<object>() });
                throw new InvalidOperationException("unexpected batch inbox request");
            }));
            var paths = new EnvelopePaths(Path.Combine(root, "inbox-" + test, "profile"), Path.Combine(root, "inbox-" + test, "local"));
            EnvelopeClientEngine Open()
            {
                var engine = new EnvelopeClientEngine(proxy, store, paths, new DiagnosticLogService(paths.Logs),
                    null, new("admin", ["https://relay.test/"], config.ClusterId), http)
                {
                    TimingForVerification = (stage, request, status) => probe?.Trace(stage, request, status),
                };
                // Never install the verification shortcut for HTTP scenarios.
                if (!transport) engine.DeviceRosterLookupForVerification = async (key, byDevice, token) =>
                {
                    if (byDevice && key == senderId && ++lookups >= 3)
                    {
                        if (busy) throw new EnvelopeHaServerException("BUSY", HttpStatusCode.ServiceUnavailable);
                        if (scenario == "unknown-device")
                            throw new EnvelopeHaServerException("AUTH_FAILED", HttpStatusCode.Forbidden, reason: "UNKNOWN_DEVICE");
                        if (scenario == "yield" && lookups == 3)
                        {
                            blocked.SetResult();
                            await release.Task.WaitAsync(token);
                        }
                        if (scenario == "cancel" && !cancellation.IsCancellationRequested)
                        {
                            cancellation.Cancel();
                            token.ThrowIfCancellationRequested();
                        }
                    }
                    return await relay.Lookup(key, byDevice, token);
                };
                engine.DeviceEnvelopeDeliveryForVerification = (_, _) => Task.FromResult(new DeliveryResult("offline", DeliveryState.Pending, "test"));
                engine.InboxCommitted += (_, _) => notices.Add((Count(engine.State), Count(store.Read())));
                return engine;
            }
            var droppedFault = probe?.StopsSync == true;
            if (fail || droppedFault || scenario == "cancel")
            {
                await using var first = Open();
                await first.InitializeAsync();
                if (droppedFault)
                {
                    // A finite guard also catches accidentally sleeping through a long Retry-After.
                    using var guard = new CancellationTokenSource(TimeSpan.FromSeconds(8));
                    try
                    {
                        await first.SynchronizeAsync(guard.Token);
                        throw new InvalidOperationException($"{test} returned without stopping");
                    }
                    catch (IOException error) { probe!.CheckStop(error); }
                    if (scenario is "first-limit" or "last-limit" or "invalid-limit" or "dual-failure")
                    {
                        // The next sync on the same client must still respect Retry-After.
                        await MustThrow<IOException>(() => first.SynchronizeAsync(guard.Token));
                    }
                }
                else if (fail) await MustThrow<IOException>(() => first.SynchronizeAsync());
                else await MustThrow<OperationCanceledException>(() => first.SynchronizeAsync(cancellation.Token));
                Require((fail ? writes.SequenceEqual([5]) : writes.Count == 0) && signed.Count == 0 &&
                    uploaded.Count == 0 && notices.Count == 0, "aborted batches emit neither notifications nor results");
                foreach (var state in new[] { first.State, store.Read() })
                    Require(state.Messages.SequenceEqual(initial.Messages) && state.ReceivedCounters.SequenceEqual(initial.ReceivedCounters) &&
                        state.ReceivedCounterArchive.SequenceEqual(initial.ReceivedCounterArchive) &&
                        state.MultiDeviceAccount!.AppliedEvents.SequenceEqual(initial.MultiDeviceAccount!.AppliedEvents) &&
                        state.RecipientResultOutbox.SequenceEqual(initial.RecipientResultOutbox),
                        "aborted batches restore the entire inbox and replay state before restart");
                if (probe is not null)
                {
                    probe.CheckFinished(store.Read());
                    if (droppedFault)
                    {
                        Require(lookups == 0 && receipts.SequenceEqual(items.Keys) &&
                            first.State.DeferredMailboxEnvelopes.SequenceEqual(initial.DeferredMailboxEnvelopes) &&
                            store.Read().DeferredMailboxEnvelopes.SequenceEqual(initial.DeferredMailboxEnvelopes),
                            "a stopped sync must not retry individual members or defer the page");
                        if (scenario == "invalid-leader")
                        {
                            // Same engine and server instance. Its old leader proof has not expired.
                            // Do not force discovery in the test or replace/reset the client.
                            receipts.Clear();
                            probe = new("recover-leader", actor, sender, senderPrimary, native, relay, initial);
                            var resumed = await first.SynchronizeAsync();
                            var saved = store.Read();
                            probe.CheckFinished(saved);
                            Require(resumed is { Imported: 5, Acknowledged: 5, Quarantined: 0 } &&
                                writes.SequenceEqual([5]) && Count(saved) == 5 && receipts.SequenceEqual(items.Keys) &&
                                signed.SequenceEqual(items.Keys) && uploaded.SequenceEqual(items.Keys) &&
                                saved.RecipientResultOutbox.Where(r => items.ContainsKey(r.EnvelopeId))
                                    .All(r => Intact(saved, r) && r.Replicated),
                                "fresh leader must commit the previously untouched page exactly once");
                        }
                        continue;
                    }
                    probe = new("full", actor, sender, senderPrimary, native, relay, initial);
                }
                fail = false;
                lookups = 0;
                writes.Clear();
                receipts.Clear();
            }
            await using var engine = Open();
            await engine.InitializeAsync();
            if (scenario == "yield")
            {
                var sync = engine.SynchronizeAutomaticallyAsync();
                await blocked.Task.WaitAsync(TimeSpan.FromSeconds(5));
                var send = engine.SendTextAsync(engine.State.Contacts.Single().KeyId, "queued during inbox batch");
                release.SetResult();
                var partial = await sync;
                await send;
                Require(partial.YieldedForSend && partial.Imported == 0 && Count(store.Read()) == 0 &&
                    uploaded.Count == 0 && signed.Count == 0 && notices.Count == 0,
                    "yield during roster checks without committing any member of the page");
                if (probe is not null)
                {
                    probe.CheckFinished(store.Read());
                    probe = new("full", actor, sender, senderPrimary, native, relay, initial);
                }
                receipts.Clear();
            }
            if (busy)
            {
                var deferred = await engine.SynchronizeAsync();
                var snapshot = store.Read();
                Require(deferred is { Imported: 0, Acknowledged: 5, Quarantined: 0 } && Count(snapshot) == 0 &&
                    snapshot.DeferredMailboxEnvelopes.Count == 5 && notices.Count == 0 &&
                    signed.Count == 5 && uploaded.Count == 5 && items.Keys.ToHashSet().SetEquals(signed) &&
                    items.Keys.ToHashSet().SetEquals(uploaded) && snapshot.RecipientResultOutbox.Where(r => items.ContainsKey(r.EnvelopeId))
                        .All(r => Intact(snapshot, r) && r.Replicated && r.ResultSequence == "1"),
                    "a busy directory permits only durable deferred proofs and retains the original ciphertext");
                probe?.CheckFinished(snapshot);
                signed.Clear();
                uploaded.Clear();
                busy = false;
            }
            var synced = scenario == "automatic-tail" ? await engine.SynchronizeAutomaticallyAsync()
                : await engine.SynchronizeAsync();
            var durable = store.Read();
            if (scenario != "busy") probe?.CheckFinished(durable);
            if (transport) Require(lookups == 0, "HTTP cases cannot use the roster lookup delegate");
            if (scenario == "twenty-one")
            {
                Require(synced is { Imported: 21, Acknowledged: 20 } && lookups == 21 && signed.Count == 20 &&
                    uploaded.Count == 20 && writes.SequenceEqual([5, 10, 15, 20, 21]) && receipts.SequenceEqual(items.Keys) &&
                    EnvelopeClientEngine.HasMoreHaResults(synced, durable.RecipientResultOutbox, actor),
                    "a full result group leaves the unsigned twenty-first member eligible for immediate catch-up");
                receipts.Clear();
                var last = await engine.SynchronizeAsync();
                var final = store.Read();
                Require(last is { Duplicates: 21, Imported: 0, Acknowledged: 1 } &&
                    !EnvelopeClientEngine.HasMoreHaResults(last, final.RecipientResultOutbox, actor) &&
                    receipts.SequenceEqual(items.Keys) && signed.SequenceEqual(items.Keys) && uploaded.SequenceEqual(items.Keys) &&
                    final.RecipientResultOutbox.Where(r => items.ContainsKey(r.EnvelopeId)).All(r => Intact(final, r) && r.Replicated) &&
                    store.Saves == signingStart + 23, "the tail signs and uploads only once without touching the first twenty");
                continue;
            }
            Require(synced.Imported + synced.Duplicates == valid && synced.Quarantined == page.Length - valid &&
                Count(durable) == valid && synced.Acknowledged == page.Length &&
                durable.RecipientResultOutbox.Where(r => items.ContainsKey(r.EnvelopeId)).All(r => Intact(durable, r) && r.Replicated) &&
                signed.Count == page.Length && uploaded.Count == page.Length && items.Keys.ToHashSet().SetEquals(signed) &&
                items.Keys.ToHashSet().SetEquals(uploaded) && receipts.SequenceEqual(items.Keys), "all members processed exactly once: " + scenario);
            if (scenario == "unknown-device")
            {
                Require(notices.Count == 0 && writes.Count == 0 && (transport || lookups >= 5),
                    "a disappearing sender prevents stale roster authorization, including the first two members");
                continue;
            }
            Require(notices.Count != 0 && notices.All(n => n.Memory > 0 && n.Memory == n.Disk),
                "the inbox must already be readable from the store on every notification");
            if (scenario == "invalid-member" || scenario == "yield" && !transport) continue;
            if (scenario == "busy")
            {
                Require(synced.Pulled == 0 && synced.Imported == 5 && durable.DeferredMailboxEnvelopes.Count == 0 &&
                    durable.RecipientResultOutbox.Where(r => items.ContainsKey(r.EnvelopeId)).All(r => r.ResultSequence == "2"),
                    "after directory recovery the retained ciphertext resolves each deferred proof with a new signature");
                continue;
            }
            Require(writes.SequenceEqual(scenario == "automatic-tail" ? [5, 10, 15, 20, 21] : scenario == "six" ? [5, 6] : [size]) &&
                (transport || lookups == valid) && synced.Imported == valid && notices.All(n => n.Disk >= Math.Min(5, size)), "one durable transaction for at most five independently authenticated messages");
            var priorNotices = notices.Count;
            var saves = store.Saves;
            receipts.Clear();
            var again = await engine.SynchronizeAsync();
            Require(again is { Imported: 0, Acknowledged: 0 } && again.Duplicates == valid && receipts.SequenceEqual(items.Keys) &&
                store.Saves == saves && signed.Count == valid && uploaded.Count == valid && notices.Count == priorNotices &&
                store.Read().Messages.SequenceEqual(durable.Messages), "repeated pulls verify all proofs without another application or signature");
            probe?.CheckFinished(store.Read());
            if (scenario == "five")
            {
                Require(saves == signingStart + 6, "five signatures use one forced write, followed by five individual reply writes");
                await VerifyRecipientResultBatchAsync(native, beforeSigning!, beforeUpload!, page.Select(m => m.binding).ToArray(),
                    config, relay, root);
            }
        }
        Console.WriteLine("[PASS] Authenticated roster HTTP pairs, final serial barrier, rotation, revocation, retry, rebind, rollback, cancellation and yield");
        Console.WriteLine("[PASS] Roster HTTP terminal headers, unreadable error bodies, invalid sibling precedence and same-engine rediscovery");
        Console.WriteLine("[PASS] Inbox batch durability, native results, replay, write rollback, cancellation, invalid member and send priority");
        Console.WriteLine("[PASS] Fresh sender lookup, unknown device rejection, busy directory deferral and signed recovery");
    }
}
