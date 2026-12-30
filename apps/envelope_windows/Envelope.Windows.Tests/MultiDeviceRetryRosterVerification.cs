using System.Net;
using System.Net.Sockets;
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
    private static async Task VerifyRetryRosterAsync(EnvelopeNativeClient native, Store source, Relay relay,
        string root, string logical, string activeKey, string revokedKey, EnvelopeClientEngine receiver)
    {
        var pending = source.Read().PendingEnvelopes.Where(p => p.LogicalMessageId == logical).ToArray();
        var active = pending.Single(p => p.RecipientKeyId == activeKey);
        var retired = pending.Single(p => p.RecipientKeyId == revokedKey);
        Require(pending.Length == 2 && pending.All(p => p.DeliveryState == DeliveryState.Pending),
            "two initial pending device envelopes before retry");
        var proxy = DispatchProxy.Create<IEnvelopeNativeClient, HaProtocolVerification.HaNativeProxy>();
        var bridge = (HaProtocolVerification.HaNativeProxy)(object)proxy;
        bridge.OtherCalls = native;
        bridge.Dispatch = input =>
        {
            var cmd = Element(input);
            return cmd.GetProperty("op").GetString() switch
            {
                "verify_config" => cmd.GetProperty("config"),
                "verify_status" => cmd.GetProperty("status"),
                "verify_receipt" => cmd.GetProperty("receipt"),
                _ => native.HaV2(input),
            };
        };
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var config = new HaClusterConfig(2, "retry-ownership", "1", "1",
            [new("S1", "https://relay.test/", "key", "disk")], ["S1", "S2", "Q"],
            (now - 1000).ToString(), (now + 60000).ToString(), "offline");
        var owner = active.RecipientAccountKeyId!;
        var oldRoster = Element(source.Read().MultiDeviceAccount!.PeerRosters[owner]);
        var currentRoster = (await relay.Lookup(owner, false, default)).GetProperty("roster");
        var version = currentRoster.GetProperty("roster_version").GetUInt64();
        Require(version > oldRoster.GetProperty("roster_version").GetUInt64(), "retry fixture has a newer signed roster");
        var afterRevocation = native.MultiDevice(EnvelopeHaProtocol.Serialize(new
        {
            op = "create_roster", root_identity_json = receiver.State.MultiDeviceAccount!.RootIdentityJson,
            roster_version = version + 1,
            devices = currentRoster.GetProperty("devices").EnumerateArray().Where(device =>
                device.GetProperty("device_id").GetString() != receiver.State.DeviceId).ToArray(),
            revoked_device_ids = currentRoster.GetProperty("revoked_device_ids").EnumerateArray()
                .Select(device => device.GetString()).Append(receiver.State.DeviceId).ToArray(),
            now_unix_ms = now, roster_expires_at_unix_ms = now + 3_600_000,
        })).GetProperty("roster");
        foreach (var scenario in new[] { "manual", "automatic", "status", "lookup-down", "wrong-owner",
            "withdrawn-contact", "stale-roster", "save-failure", "sender-generation", "recipient-generation",
            "route-good", "route-drop", "route-unsigned", "route-bad-result", "route-forged",
            "route-old", "route-ticket-device", "route-expired", "route-other-key", "route-missing",
            "route-directory-down", "route-revocation", "route-prior-result", "route-drop-revoked", "route-ack-save" })
        {
            var state = source.Read();
            var store = new Store();
            if (scenario == "stale-roster")
            {
                state.MultiDeviceAccount!.PeerRosters[owner] = currentRoster.GetRawText();
                state.MultiDeviceAccount.RosterVersions[owner] = version;
            }
            if (scenario is "sender-generation" or "recipient-generation")
            {
                var index = state.PendingEnvelopes.FindIndex(p => p.EnvelopeId == active.EnvelopeId);
                var pair = active.DevicePair!;
                state.PendingEnvelopes[index] = active with { DevicePair = scenario == "sender-generation"
                    ? pair with { SenderGeneration = pair.SenderGeneration + 1 }
                    : pair with { RecipientGeneration = pair.RecipientGeneration + 1 } };
            }
            if (scenario == "wrong-owner")
            {
                var index = state.PendingEnvelopes.FindIndex(p => p.EnvelopeId == active.EnvelopeId);
                state.PendingEnvelopes[index] = active with { RecipientAccountKeyId = state.MultiDeviceAccount!.AccountKeyId };
            }
            if (scenario == "withdrawn-contact")
            {
                var contact = state.Contacts.Single();
                state.MultiDeviceAccount!.ContactTombstones[contact.KeyId] = contact;
                state.Contacts.Clear();
            }
            // Make only these two synthetic children due. Never alter the
            // operating system clock, actual expiry, operation or ciphertext.
            for (var i = 0; i < state.PendingEnvelopes.Count; i++)
                if (state.PendingEnvelopes[i].LogicalMessageId == logical)
                    state.PendingEnvelopes[i] = state.PendingEnvelopes[i] with { NextAttemptAtUnixMs = now - 1 };
            await store.SaveAsync(state);
            var attempts = new List<string>();
            var route = scenario.StartsWith("route-", StringComparison.Ordinal);
            var expectFrame = scenario is "route-good" or "route-drop" or "route-unsigned" or "route-bad-result"
                or "route-drop-revoked" or "route-ack-save";
            using var listener = route ? new TcpListener(IPAddress.Loopback, 0) : null;
            listener?.Start();
            var port = listener?.LocalEndpoint is IPEndPoint address ? address.Port : 0;
            var lookups = 0;
            var sentRouteReply = false;
            Func<Task>? duringLookup = null;
            using var limit = new CancellationTokenSource(TimeSpan.FromSeconds(12));
            var dropped = 0;
            var frame = expectFrame ? ReceiveDeviceFrameAsync(listener!, receiver, active, scenario,
                () => Interlocked.Exchange(ref dropped, 1), limit.Token) : null;
            HttpResponseMessage Reply(object body) => new(HttpStatusCode.OK) { Content = new StringContent(EnvelopeHaProtocol.Serialize(body)) };
            using var http = new HttpClient(new HaProtocolVerification.TestHandler(async (request, token) =>
            {
                var uri = request.RequestUri!;
                if (uri.AbsolutePath == "/v2/cluster/config") return Reply(config);
                if (uri.AbsolutePath == "/v2/cluster/status")
                    return Reply(new HaClusterStatus(2, config.ClusterId, "1", "1", "S1", "disk", Uri.UnescapeDataString(uri.Query[7..]),
                        "leader", "normal", "S1", "1", "1", "1", true, "OK", now.ToString(), (now + 60000).ToString(), ["account-devices","ha-v2"], "offline"));
                if (scenario == "status" && uri.AbsolutePath.EndsWith("/pull"))
                    return Reply(new { protocol_version = 2, items = Array.Empty<object>() });
                if (scenario == "status" && uri.AbsolutePath.EndsWith("/status"))
                    return Reply(new { items = pending.Select(child => new { binding = EnvelopeHaProtocol.Binding(child) }).ToArray() });
                if (route && uri.AbsolutePath == "/v2/routes/lookup")
                {
                    lookups++;
                    if (duringLookup is not null) await duringLookup();
                    var requestJson = Element(await request.Content!.ReadAsStringAsync(token));
                    var bytes = requestJson.GetProperty("body_b64").GetString()!.Replace('-', '+').Replace('_', '/');
                    using var query = JsonDocument.Parse(Convert.FromBase64String(bytes.PadRight((bytes.Length + 3) / 4 * 4, '=')));
                    Require(query.RootElement.GetProperty("owner_key_id").GetString() == active.RecipientKeyId &&
                        query.RootElement.GetProperty("device_id").GetString() == active.DevicePair!.RecipientDeviceId,
                        "route request must use the original authorized device");
                    if (scenario == "route-missing")
                    {
                        sentRouteReply = true;
                        return Reply(new { endpoint = (object?)null, object_version = "0" });
                    }
                    var deviceId = receiver.State.DeviceId;
                    var ticket = new EnvelopeP2pTicket(scenario == "route-ticket-device" ? "wrong" : deviceId,
                        ["127.0.0.1"], port, now - 5000, scenario == "route-expired" ? now - 1 : now + 60_000);
                    var signer = scenario == "route-other-key" ? state.Identity!.IdentityJson : receiver.State.Identity!.IdentityJson;
                    var signed = native.CreateDeviceEndpointUpdate(signer, deviceId, ticket.Encode(),
                        Guid.NewGuid().ToString("N"), scenario == "route-old" ? version - 1 : version);
                    var endpoint = EnvelopeHaProtocol.Deserialize<DeviceEndpointUpdateDto>(signed.EndpointJson);
                    if (scenario == "route-forged") endpoint = endpoint with { SessionId = "changed" };
                    var reply = Reply(new { endpoint, object_version = "1" });
                    sentRouteReply = true;
                    return reply;
                }
                Require(uri.AbsolutePath == "/v2/envelopes", "only the test mailbox may receive encrypted retry work");
                var payload = Element(await request.Content!.ReadAsStringAsync(token));
                var operation = payload.GetProperty("auth").GetProperty("operation_id").GetString()!;
                attempts.Add(operation);
                var child = pending.Single(p => p.Ha!.OperationId == operation);
                var body = payload.GetProperty("body_b64").GetString()!.Replace('-', '+').Replace('_', '/');
                using var decoded = JsonDocument.Parse(Convert.FromBase64String(body.PadRight((body.Length + 3) / 4 * 4, '=')));
                Require(decoded.RootElement.GetProperty("envelope_b64").GetString() == child.EnvelopeBase64.TrimEnd('=') &&
                    EnvelopeHaProtocol.Deserialize<HaEnvelopeBinding>(decoded.RootElement.GetProperty("binding").GetRawText()) == EnvelopeHaProtocol.Binding(child),
                    "store request retains exact ciphertext and signed binding");
                return Reply(new { storage_state = "replicated", delivery_state = "pending", envelope_id = child.EnvelopeId });
            }));
            var paths = new EnvelopePaths(Path.Combine(root, "retry-" + scenario, "profile"), Path.Combine(root, "retry-" + scenario, "local"));
            await using var engine = new EnvelopeClientEngine(proxy, store, paths, new DiagnosticLogService(paths.Logs),
                null, new("admin", ["https://relay.test/"], config.ClusterId), http);
            if (route) engine.DeviceRouteLoopbackPortForVerification = port;
            engine.DeviceRosterLookupForVerification = (key, device, token) =>
            {
                if ((scenario == "route-revocation" || scenario == "route-drop-revoked" && Volatile.Read(ref dropped) != 0)
                    && key == owner && lookups != 0)
                    return Task.FromResult(JsonSerializer.SerializeToElement(new { roster = afterRevocation,
                        object_version = (version + 1).ToString() }));
                if (scenario == "route-directory-down" && key == owner && lookups != 0)
                    throw new HttpRequestException("target directory unavailable after lookup");
                if (key == owner && scenario == "lookup-down") throw new HttpRequestException("directory unavailable");
                if (key == owner && scenario == "stale-roster")
                    return Task.FromResult(JsonSerializer.SerializeToElement(new { roster = oldRoster, object_version = "1" }));
                return relay.Lookup(key, device, token);
            };
            await engine.InitializeAsync();
            if (scenario == "route-prior-result")
                duringLookup = async () =>
                {
                    var original = await InvokeAsync<string?>(receiver, "SignRecipientResultCoreAsync", active.EnvelopeId,
                        CancellationToken.None, active.Ha!.SenderKeyId);
                    Require(await InvokeAsync<bool>(engine, "ApplyRecipientResultCoreAsync", active.EnvelopeId,
                        original!, active.RecipientContactJson!, CancellationToken.None), "in-flight receipt must persist");
                };
            var failedSave = false;
            if (scenario == "route-ack-save")
                store.FailWhen = saved =>
                {
                    if (saved.PendingEnvelopes.Single(p => p.EnvelopeId == active.EnvelopeId).Ha!.RecipientResultJson is null)
                        return false;
                    failedSave = true;
                    return true;
                };
            if (scenario == "save-failure")
                store.FailWhen = saved =>
                {
                    if (saved.MultiDeviceAccount!.RosterVersions[owner] != version) return false;
                    failedSave = true;
                    return true;
                };
            int delivered;
            if (scenario == "status")
            {
                await engine.SynchronizeAsync();
                delivered = store.Read().PendingEnvelopes.Count(p => p.LogicalMessageId == logical && p.Ha!.StorageState == HaStorageState.Replicated);
            }
            else delivered = scenario == "automatic" ? await engine.RetryPendingAutomaticallyAsync() : await engine.RetryPendingAsync();
            Console.WriteLine($"[retry] {scenario}: active={attempts.Count(id => id == active.Ha!.OperationId)}, revoked={attempts.Count(id => id == retired.Ha!.OperationId)}, accepted={delivered}");
            Require(!attempts.Contains(retired.Ha!.OperationId), "revoked device must not receive a new submission");
            if (route)
            {
                Require(lookups == 1 && sentRouteReply, "one lookup only for the valid device");
                if (scenario == "route-ack-save") Require(failedSave, "receipt save failure must occur");
                if (frame is not null)
                {
                    if (!frame.IsCompleted && attempts.Count > 0 && !listener!.Pending())
                        await Task.WhenAny(frame, Task.Delay(500));
                    Require(frame.IsCompleted, "expected a TCP frame, not a silent mailbox fallback");
                    await frame;
                }
                Require(!listener!.Pending(), "no unauthorized or repeated frames");
                var sent = store.Read().PendingEnvelopes.Single(p => p.EnvelopeId == active.EnvelopeId);
                Require(sent.DevicePair == active.DevicePair && sent.Ha!.OperationId == active.Ha!.OperationId &&
                    sent.Ha.EnvelopeSha256 == active.Ha.EnvelopeSha256, "bound original device and ciphertext");
                Console.WriteLine($"[route] {scenario}: queries={lookups}, frames={(frame is null ? 0 : 1)}, mailbox={attempts.Count}, signed={sent.Ha!.RecipientResultJson is not null}");
                if (scenario is "route-revocation" or "route-drop-revoked")
                    Require(store.Read().MultiDeviceAccount!.RosterVersions[owner] == version + 1, "signed revocation persisted");
                if (scenario is "route-good" or "route-prior-result")
                {
                    Require(delivered == 1 && attempts.Count == 0 && sent.Ha!.RecipientResultJson is not null &&
                        sent.DeliveryState == DeliveryState.Delivered && sent.EnvelopeBase64.Length == 0,
                        "only a durable signed recipient result suppresses mailbox fallback");
                    continue;
                }
                Require(sent.Ha!.RecipientResultJson is null, "never claim delivery without exact proof");
            }
            var allowed = scenario is "manual" or "automatic" or "status" or "withdrawn-contact" ||
                route && scenario is not ("route-revocation" or "route-directory-down" or "route-drop-revoked");
            Require(attempts.SequenceEqual(allowed ? [active.Ha!.OperationId] : Array.Empty<string>()) &&
                delivered == attempts.Count, "only a confirmed active child may retry with its original operation");
            var snapshot = store.Read();
            if (scenario == "save-failure")
                Require(failedSave && snapshot.MultiDeviceAccount!.RosterVersions[owner] < version,
                    "directory advance and device authorization roll back together");
            if (scenario == "stale-roster")
                Require(snapshot.MultiDeviceAccount!.RosterVersions[owner] == version,
                    "replay must not lower the durable account version");
            foreach (var original in pending)
            {
                var saved = snapshot.PendingEnvelopes.Single(p => p.EnvelopeId == original.EnvelopeId);
                Require(saved.RecipientKeyId == original.RecipientKeyId && saved.EnvelopeBase64 == original.EnvelopeBase64 &&
                    saved.Ha!.OperationId == original.Ha!.OperationId && saved.Ha.EnvelopeSha256 == original.Ha.EnvelopeSha256,
                    "never reseal or redirect to the replacement device");
                if (!allowed || original == retired)
                    Require(saved.DeliveryState == DeliveryState.Pending && saved.NextAttemptAtUnixMs > now,
                        "unconfirmed recipients keep retryable ciphertext and backoff");
            }
        }
        Require(receiver.State.Messages.Count(m => m.Text == "retry check") == 1, "one logical message after replay");
        Console.WriteLine("[PASS] Device route, real TCP, recipient signature, replay and exact mailbox fallback");
        Console.WriteLine("[PASS] Retry ownership, signed roster revocation, replacement, directory failure and key binding");
    }

    private static async Task ReceiveDeviceFrameAsync(TcpListener listener, EnvelopeClientEngine receiver,
        PendingEnvelopeRecord expected, string scenario, Action onDrop, CancellationToken token)
    {
        using var socket = await listener.AcceptTcpClientAsync(token);
        using var stream = socket.GetStream();
        var raw = await EnvelopeP2pTransport.ReadFrameAsync(stream, token);
        var b64 = Convert.ToBase64String(raw).Replace('+', '-').Replace('/', '_').TrimEnd('=');
        Require(b64 == expected.EnvelopeBase64.TrimEnd('='), "P2P ciphertext differs from the original");
        var imported = await receiver.ImportEnvelopeAsync(b64, expected.Ha!.SenderKeyId, token);
        Require(imported.Duplicate == (scenario != "route-good"), "receive once then deduplicate");
        if (scenario is "route-drop" or "route-drop-revoked")
        {
            onDrop(); // Publish the simulated revocation before the socket closes.
            return;
        }
        var ack = EnvelopeP2pAck.Ok(expected.EnvelopeId, "received");
        var signed = await InvokeAsync<string?>(receiver, "SignRecipientResultCoreAsync", expected.EnvelopeId, token,
            expected.Ha.SenderKeyId);
        Require(signed is not null, "durable receiver has a signed result");
        if (scenario == "route-bad-result") signed = signed!.Replace("delivered", "rejected", StringComparison.Ordinal);
        if (scenario != "route-unsigned") ack = ack with { RecipientResultJson = signed };
        await EnvelopeP2pTransport.WriteFrameAsync(stream, ack.ToJsonBytes(), token);
    }
}
