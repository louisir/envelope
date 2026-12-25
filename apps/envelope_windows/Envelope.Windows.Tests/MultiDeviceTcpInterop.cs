using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;
using Envelope.Windows.Core.Security;

namespace Envelope.Windows.Tests;

internal static partial class MultiDeviceAccountVerification
{
    // Test-only transport. Never use a discovered address or an unpinned port.
    private static async Task TcpExchange(EnvelopeClientEngine win, EnvelopeClientEngine peer,
        Store peerStore, Relay relay, EnvelopeNativeClient native, JsonElement initial,
        JsonElement certificate, Func<string, Task<JsonElement>> receive,
        Func<string, object, Task> publish, CancellationToken token)
    {
        var fixture = await receive("relay.json");
        var baseUri = new Uri(fixture.GetProperty("s1_url").GetString()!);
        Require(baseUri.Scheme == "http" && baseUri.Host == "127.0.0.1" && baseUri.Port > 1024 &&
            baseUri.AbsolutePath == "/" && baseUri.UserInfo == "", "isolated HTTP fixture");
        using var http = new HttpClient(new HttpClientHandler { UseProxy = false, AllowAutoRedirect = false })
            { BaseAddress = baseUri, Timeout = TimeSpan.FromSeconds(10) };
        var protocol = new EnvelopeHaProtocol(native);
        var configJson = fixture.GetProperty("config").GetRawText();
        var admin = fixture.GetProperty("admin_public").GetString()!;
        static long Now() => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var config = protocol.VerifyConfig(configJson, admin, Now());
        Require(config.ClusterId.StartsWith("lab-tcp-", StringComparison.Ordinal), "test cluster");
        static string B64(byte[] b) => Convert.ToBase64String(b).Replace('+','-').Replace('/','_').TrimEnd('=');
        static byte[] Raw(string s) => Convert.FromBase64String(s.Replace('-','+').Replace('_','/').PadRight((s.Length+3)/4*4,'='));
        var sender = peer.State.Identity!;
        async Task<JsonElement> Post(string path, string kind, object data, string? op = null,
            string? signer = null, string? actor = null)
        {
            var body = Encoding.UTF8.GetBytes(EnvelopeHaProtocol.Serialize(data));
            var auth = new {
                protocol_version = 2, cluster_id = config.ClusterId, control_generation = config.ControlGeneration,
                config_epoch = config.ConfigEpoch, actor_id = actor ?? sender.KeyId,
                operation_id = op ?? Guid.NewGuid().ToString("N"),
                nonce = B64(RandomNumberGenerator.GetBytes(32)), requested_at = EnvelopeHaProtocol.Decimal(Now()),
                request_kind = kind, body_sha256 = B64(SHA256.HashData(body)), signature = ""
            };
            var signed = native.HaV2(EnvelopeHaProtocol.Serialize(new { op = "sign_request",
                identity_json = signer ?? sender.IdentityJson, auth, body_b64 = B64(body) }));
            using var content = new StringContent(signed.GetRawText(), Encoding.UTF8, "application/json");
            using var response = await http.PostAsync("v2/" + path, content, token);
            if (!response.IsSuccessStatusCode) throw new IOException($"test relay {kind} {response.StatusCode}");
            return Element(await response.Content.ReadAsStringAsync(token));
        }

        var own = win.State.MultiDeviceAccount!;
        var other = peer.State.MultiDeviceAccount!;
        foreach (var (account, roster, prior) in new[] {
            (own, initial, "0"), (own, Element(own.OwnRosterJson), "1"),
            (other, Element(other.OwnRosterJson), "0") })
        {
            var result = await Post("accounts/devices", "publish_device_roster",
                new { roster, expected_version = prior }, signer: account.RootIdentityJson!, actor: account.AccountKeyId);
            Require(result.GetProperty("status").GetString() == "replicated", "roster not replicated");
        }
        var android = certificate.GetProperty("device_contact");
        var key = android.GetProperty("key_id").GetString()!;
        var device = certificate.GetProperty("device_id").GetString()!;
        var peerCert = Element(other.OwnRosterJson).GetProperty("devices")[0];
        var peerDevice = peerCert.GetProperty("device_id").GetString()!;
        using var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start(2);
        var port = ((IPEndPoint)listener.LocalEndpoint).Port;
        var now = Now();
        var ticket = new EnvelopeP2pTicket(peerDevice, ["127.0.0.1"], port, now, now + 120000).Encode();
        var announcement = native.CreateDeviceEndpointUpdate(sender.IdentityJson, peerDevice,
            ticket, Guid.NewGuid().ToString("N"), 1, 120);
        await Post("devices/register", "register_route", new {
            owner_contact = Element(announcement.OwnerContactJson), endpoint = Element(announcement.EndpointJson),
            expected_version = "0" });
        await publish("tcp-ready.json", new { port });
        var pinned = (await receive("tcp-android.json")).GetProperty("port").GetInt32();
        await using var transport = new EnvelopeP2pTransport();
        string? dropped = null;
        for (var i = 0; i < 2; i++)
        {
            var msg = await peer.SendTextAsync(own.AccountKeyId, $"tcp-w-{i}");
            var targets = relay.Messages.Where(p => p.LogicalMessageId == msg.LogicalMessageId).ToArray();
            Require(targets.Length == 2, "unexpected device fanout");
            var local = targets.Single(p => p.RecipientKeyId == win.State.Identity!.KeyId);
            var child = targets.Single(p => p.RecipientKeyId == key);
            var binding = EnvelopeHaProtocol.Binding(child);
            var original = Raw(child.EnvelopeBase64);
            Require(B64(SHA256.HashData(original)) == binding.EnvelopeSha256, "original hash mismatch");
            async Task Confirm(PendingEnvelopeRecord item, string result)
            {
                Require(await InvokeAsync<bool>(peer, "ApplyRecipientResultCoreAsync", item.EnvelopeId,
                    result, item.RecipientContactJson!, token), "no verified outcome");
                var saved = await peerStore.Vault!.LoadAsync(token);
                Require(saved.PendingEnvelopes.Single(p => p.EnvelopeId == item.EnvelopeId)
                    .Ha!.RecipientResultJson is not null, "receipt not durable");
            }
            var imported = await win.ImportEnvelopeAsync(local.EnvelopeBase64, sender.KeyId, token);
            Require(!imported.Duplicate, "unexpected duplicate sibling");
            await Confirm(local, (await InvokeAsync<string?>(win, "SignRecipientResultCoreAsync",
                local.EnvelopeId, token, sender.KeyId))!);
            var found = await Post("routes/lookup", "lookup_route", new { owner_key_id = key, device_id = device });
            var signed = native.HaV2(EnvelopeHaProtocol.Serialize(new { op = "verify_device_endpoint",
                contact = android, endpoint = found.GetProperty("endpoint") }));
            var encoded = signed.GetProperty("p2p_ticket").GetString()!;
            var target = EnvelopeP2pTicket.Parse(encoded);
            Require(target.Addresses is ["127.0.0.1"] && target.Port == pinned && pinned > 1024 &&
                target.DeviceId == device && signed.GetProperty("device_id").GetString() == device &&
                signed.GetProperty("device_list_version").GetInt64() == 2, "wrong route");
            await publish($"plan{i}.json", new { binding = Element(EnvelopeHaProtocol.Serialize(binding)), logical = msg.LogicalMessageId, mirror_id = local.EnvelopeId });
            if (i == 0)
            {
                var ack = await transport.SendEnvelopeAsync(encoded, original, child.EnvelopeId, cancellationToken: token);
                await Confirm(child, ack.RecipientResultJson!);
                Console.WriteLine("[TCP] Windows to Flutter verified signed direct ACK");
                continue;
            }
            await MustThrow<EnvelopeP2pException>(() => transport.SendEnvelopeAsync(
                encoded, original, child.EnvelopeId, cancellationToken: token));
            var lost = await receive("lost.json");
            Require(lost.GetProperty("id").GetString() == child.EnvelopeId &&
                (await peerStore.Vault!.LoadAsync(token)).PendingEnvelopes.Single(x =>
                    x.EnvelopeId == child.EnvelopeId).Ha!.RecipientResultJson is null, "false ACK");
            var originalRow = peerStore.Read().PendingEnvelopes.Single(x => x.EnvelopeId == child.EnvelopeId);
            Require(EnvelopeHaProtocol.Binding(originalRow) == binding &&
                originalRow.EnvelopeBase64 == child.EnvelopeBase64, "fallback rewrote pending row");
            var receipt = await Post("envelopes", "store_envelope", Invoke(peer, "StoreBody",
                originalRow, sender.IdentityJson)!, binding.OperationId);
            protocol.VerifyReceipt(configJson, receipt.GetRawText(), binding, admin);
            await publish("stored.json", new { id = child.EnvelopeId });
            await receive("recovered.json");
            var status = await Post($"delivery/{sender.KeyId}/status", "delivery_status", new { bindings = new[] { binding } });
            var item = status.GetProperty("items").EnumerateArray().Single();
            Require(EnvelopeHaProtocol.Deserialize<HaEnvelopeBinding>(item.GetProperty("binding").GetRawText()) == binding,
                "unexpected final binding");
            await Confirm(child, item.GetProperty("result").GetRawText());
            dropped = child.EnvelopeId;
            Console.WriteLine("[TCP] Windows to Flutter original recovered by signed mailbox result");
        }
        await publish("reverse.json", new { ready = true });
        string? reverseDropped = null;
        for (var index = 0; index < 2; index++)
        {
            var reverse = await receive($"reverse-plan{index}.json");
            var id = reverse.GetProperty("id").GetString()!;
            var logical = reverse.GetProperty("logical").GetString()!;
            var binding = EnvelopeHaProtocol.Deserialize<HaEnvelopeBinding>(reverse.GetProperty("binding").GetRawText());
            Require(binding.EnvelopeId == id && binding.SenderKeyId == key && binding.RecipientKeyId == sender.KeyId &&
                binding.EnvelopeSha256 == reverse.GetProperty("sha256").GetString(), "unexpected reverse target");
            string originalBytes;
            string signedResult;
            using (var socket = await listener.AcceptTcpClientAsync(token))
            {
                using var stream = socket.GetStream();
                var raw = await EnvelopeP2pTransport.ReadFrameAsync(stream, token);
                Require(B64(SHA256.HashData(raw)) == reverse.GetProperty("sha256").GetString(), "wrong reverse frame");
                originalBytes = B64(raw);
                var first = await peer.ImportEnvelopeAsync(B64(raw), key, token);
                var persisted = await peerStore.Vault!.LoadAsync(token);
                Require(!first.Duplicate && first.Message.EnvelopeId == id && first.Message.LogicalMessageId == logical &&
                    persisted.Messages.Count(x => x.LogicalMessageId == logical && x.Text == $"tcp-a-{index}") == 1,
                    "incoming missing before ACK");
                var proof = await InvokeAsync<string?>(peer, "SignRecipientResultCoreAsync", id, token, key);
                Require(proof != null, "no durable receipt");
                signedResult = proof!;
                if (index == 0)
                {
                    var ack = EnvelopeP2pAck.Ok(id, "received") with { RecipientResultJson = signedResult };
                    await EnvelopeP2pTransport.WriteFrameAsync(stream, ack.ToJsonBytes(), token);
                }
            }
            if (index == 1)
            {
                await publish("reverse-lost.json", new { id });
                Require((await receive("reverse-stored.json")).GetProperty("id").GetString() == id, "wrong reverse retry");
                var pull = await Post($"mailbox/{sender.KeyId}/pull", "pull_mailbox", new { limit = 50, cursor = (string?)null });
                var item = pull.GetProperty("items").EnumerateArray().Single();
                Require(EnvelopeHaProtocol.Deserialize<HaEnvelopeBinding>(item.GetProperty("binding").GetRawText()) == binding &&
                    item.GetProperty("envelope_b64").GetString() == originalBytes, "changed reverse retransmission");
                protocol.VerifyReceipt(configJson, item.GetProperty("receipt").GetRawText(), binding, admin);
                reverseDropped = id;
            }
            Require((await peer.ImportEnvelopeAsync(originalBytes, key, token)).Duplicate &&
                (await peerStore.Vault!.LoadAsync(token)).Messages.Count(x => x.LogicalMessageId == logical) == 1,
                "reverse duplicate persisted");
            if (index == 1)
            {
                var result = Element(signedResult);
                await Post($"mailbox/{sender.KeyId}/results", "record_result",
                    new { recipient_contact = peerCert.GetProperty("device_contact"), result },
                    result.GetProperty("result_id").GetString());
                await publish("reverse-recovered.json", new { id });
            }
            var mirror = reverse.GetProperty("mirror");
            var self = await win.ImportEnvelopeAsync(mirror.GetProperty("body").GetString()!, key, token);
            Require(!self.Duplicate && self.Message.LogicalMessageId == logical, "missing self mirror");
            var mirrorProof = await InvokeAsync<string?>(win, "SignRecipientResultCoreAsync",
                mirror.GetProperty("id").GetString()!, token, key);
            await publish($"mirror-proof{index}.json", new { result = Element(mirrorProof!) });
            await receive($"reverse-done{index}.json");
        }
        await publish("stop.json", new { ids = new[] { dropped, reverseDropped } });
        var final = await receive("relay-done.json");
        Require(final.GetProperty("verified").GetBoolean() &&
            final.GetProperty("ids").EnumerateArray().Select(x => x.GetString()).SequenceEqual(new[] { dropped, reverseDropped }), "replicas not closed");
        Console.WriteLine("[PASS] TCP both directions, lost ACK, original HA fallback, signed replicas, head=" +
            final.GetProperty("head").GetInt64());
    }
}
