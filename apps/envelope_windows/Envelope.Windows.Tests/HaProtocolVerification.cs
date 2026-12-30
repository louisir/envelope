using System.Text.Json;
using System.Net;
using System.Net.Sockets;
using Envelope.Windows.Core.Application;
using System.Reflection;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;

namespace Envelope.Windows.Tests;

internal static class HaProtocolVerification
{
    public static async Task RunAsync()
    {
        var fixtures = JsonDocument.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "ha-v2-vectors.json"))).RootElement;
        var vectors = fixtures.GetProperty("valid").EnumerateArray().ToDictionary(item => item.GetProperty("name").GetString()!);
        string Document(string name) => vectors[name].GetProperty("document").GetRawText();
        var native = new EnvelopeNativeClient();
        var protocol = new EnvelopeHaProtocol(native);
        var configJson = Document("cluster_config");
        var config = protocol.VerifyConfig(configJson, fixtures.GetProperty("administrator_public").GetString()!, 1790000000000);
        var statusJson = Document("cluster_status");
        var watermark = new HaClusterWatermark(config.ClusterId, "1", "1", "0");
        var status = protocol.VerifyStatus(configJson, statusJson, "client-nonce-0000000000000001", 1790000000000, watermark);
        Require(status.LeaderTerm == "9007199254740993", "term above JS safe integer retains all digits");
        var binding = EnvelopeHaProtocol.Deserialize<HaEnvelopeBinding>(fixtures.GetProperty("binding").GetRawText());
        var adminPublic = fixtures.GetProperty("administrator_public").GetString()!;
        protocol.VerifyReceipt(configJson, Document("commit_receipt"), binding, adminPublic);
        var expired = protocol.VerifyReceipt(configJson, Document("expired_commit_receipt"), binding, adminPublic);
        var stagedExpired = protocol.VerifyReceipt(configJson, Document("expired_staged_commit_receipt"), binding, adminPublic);
        Require(stagedExpired.GetProperty("storage_state").GetString() == "staged_single" &&
            stagedExpired.GetProperty("delivery_state").GetString() == "expired" &&
            stagedExpired.GetProperty("expiry_evidence").GetProperty("replica_evidence").GetArrayLength() == 2,
            "two-replica expiry of a reservation does not fabricate replicated ciphertext");
        Require(expired.GetProperty("delivery_state").GetString() == "expired" &&
            expired.GetProperty("expiry_evidence").GetProperty("replica_evidence").GetArrayLength() == 2,
            "expiry uses independently verified two-replica evidence");
        var recipient = protocol.VerifyResult(Document("recipient_delivered"), fixtures.GetProperty("recipient_contact").GetRawText(), binding);
        Require(recipient.Outcome == "delivered", "shared Rust signature vector verifies through Windows ABI");
        ExpectFailure(() => protocol.VerifyStatus(configJson, statusJson, "different-challenge", 1790000000000, watermark), "nonce mismatch");
        ExpectFailure(() => protocol.VerifyStatus(configJson, statusJson, status.Nonce, 1790000010000, watermark), "stale leadership status");
        ExpectFailure(() => protocol.VerifyStatus(configJson, statusJson, status.Nonce, 1790000000000,
            watermark with { LeaderTerm = "9007199254740994" }), "leadership rollback");
        ExpectFailure(() => protocol.VerifyResult(Document("recipient_delivered"), fixtures.GetProperty("recipient_contact").GetRawText(),
            binding with { EnvelopeId = "substituted" }), "recipient proof bound to envelope");
        ExpectFailure(() => EnvelopeHaProtocol.Element(fixtures.GetProperty("duplicate_recipient_result_json").GetString()!), "duplicate JSON fields");
        ExpectFailure(() => HaSequence.Parse("18446744073709551616"), "u64 overflow");
        ExpectFailure(() => HaSequence.Parse("01"), "noncanonical decimal");
        var pending = new PendingEnvelopeRecord("id", "recipient", "AQID", 1000,
            Ha: HaOutboundState.Create("sender", "AQID", 1000));
        pending.Ha!.Validate(pending);
        var serialized = JsonSerializer.Serialize(pending);
        var restored = JsonSerializer.Deserialize<PendingEnvelopeRecord>(serialized)!;
        Require(restored.Ha!.OperationId == pending.Ha.OperationId && restored.Ha.NotAfterUnixMs == pending.Ha.NotAfterUnixMs,
            "restart preserves original operation and deadline");
        ExpectFailure(() => restored.Ha.Validate(restored with { EnvelopeBase64 = "AQIE" }), "immutable outbox payload");
        ExpectFailure(() => (restored.Ha with { StorageState = HaStorageState.Replicated }).Validate(restored), "no unproven replication upgrade");
        var legacy = new WindowsClientState { SchemaVersion = 1 };
        legacy.PendingEnvelopes.Add(new("old", "recipient", "", 10, DeliveryState: DeliveryState.Delivered));
        legacy.Validate();
        Require(legacy.SchemaVersion == 2 && legacy.PendingEnvelopes[0].Ha is null, "legacy status never gains v2 evidence");
        var polling = Enumerable.Range(0, 205).Select(index => pending with
        {
            EnvelopeId = $"poll-{index:D3}",
            Ha = pending.Ha! with { DeliveryState = index == 204 ? HaDeliveryState.Expired : HaDeliveryState.Pending },
        }).ToArray();
        var firstPage = HaDeliveryPolling.Select(polling, null);
        var secondPage = HaDeliveryPolling.Select(polling, firstPage[^1].EnvelopeId);
        var finalPage = HaDeliveryPolling.Select(polling, secondPage[^1].EnvelopeId);
        Require(firstPage.Length == 100 && secondPage.Length == 100 && finalPage.Length == 5 &&
            finalPage[^1].Ha!.DeliveryState == HaDeliveryState.Expired,
            "poll rotation reaches later and expired records for late signed results");
        Require(HaDeliveryPolling.Select(polling, finalPage[^1].EnvelopeId)[0].EnvelopeId == firstPage[0].EnvelopeId,
            "poll cursor wraps after last outstanding record");
        var hundred = polling[^100..];
        var complete = HaDeliveryPolling.Select(hundred.Reverse().Append(polling[0] with
            { Ha = polling[0].Ha! with { DeliveryState = HaDeliveryState.Delivered } }), hundred[51].EnvelopeId, out var paged);
        Require(!paged && complete.SequenceEqual(hundred) && complete[^1].Ha!.DeliveryState == HaDeliveryState.Expired,
            "one hundred eligible records ignore an old cursor and include late proofs for expired items");
        var overLimit = polling[^101..];
        var head = HaDeliveryPolling.Select(overLimit, null, out paged);
        var tail = HaDeliveryPolling.Select(overLimit, head[^1].EnvelopeId, out var tailPaged);
        Require(paged && tailPaged && head.Length == 100 && tail.Length == 1 && head.Concat(tail).SequenceEqual(overLimit),
            "the last single item of 101 still requires a durable cursor");
        Require(HaDeliveryPolling.Select(overLimit, tail[^1].EnvelopeId, out paged).SequenceEqual(head) && paged,
            "multi-page rotation wraps after the final short page");
        Require(HaDeliveryPolling.Select([], head[^1].EnvelopeId, out paged).Length == 0 && !paged,
            "empty queues never require saving polling progress");
        var endpoint = new DeviceEndpointUpdateDto(1, "recipient", "device", 1, "updated-ticket", "session", 100, 200, "relay-validated-signature");
        var route = EnvelopeHaProtocol.Serialize(new { endpoint, object_version = "2" });
        Require(EnvelopeHaProtocol.RouteEndpoint(route, "recipient", "device", 150)?.P2pTicket == "updated-ticket", "updated transport route is usable");
        Require(EnvelopeHaProtocol.RouteEndpoint(route, "recipient", "device", 200) is null, "expired route is not used");
        ExpectFailure(() => EnvelopeHaProtocol.RouteEndpoint(route, "other-recipient", "device", 150), "route cannot substitute recipient");
        ExpectFailure(() => EnvelopeHaProtocol.RouteEndpoint(route, "recipient", "other-device", 150), "route cannot substitute device");
        await VerifyConcurrentDiscoveryAsync();
        await VerifyThreeNodeFailoverAsync();
        await VerifyAdaptiveMembershipAsync();
        await VerifyDisconnectedDiscoveryAsync();
        await VerifyBusyDiscoveryAsync();
        await VerifyLagDiscoveryAsync();
        await VerifyMailboxWatchAsync(native);
        Console.WriteLine("[PASS] HA v2 shared signatures, binding, rollback and migration verification");
    }

    private static async Task VerifyAdaptiveMembershipAsync()
    {
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        HaClusterConfig Members(string epoch, params int[] ids) => new(2, "adaptive", "1", epoch,
            ids.Select(i => new HaBusinessNode($"s{i}", $"https://relay{i}.test", $"key{i}", $"disk{i}")).ToArray(),
            ["q", "s1", "s2"], (now - 1000).ToString(), (now + 60000).ToString(), $"signed-{epoch}");
        var three = Members("3", 1, 2, 3);
        var four = Members("4", 1, 2, 3, 4);
        var six = Members("5", 1, 2, 3, 5, 6, 7);
        var two = Members("6", 5, 6);
        var conflict = Members("6", 4, 5) with { Signature = "conflicting-signature" };
        var trust = new HaDeploymentTrust("admin", three.BusinessNodes.Select(n => n.PublicUrl).ToArray(), "adaptive");
        var current = three;
        var staleSource = false;
        var rejectOrigins = false;
        var replay = false;
        var configs = new List<string>();
        var probes = new List<string>();
        var writes = new List<string>();
        var stored = new List<HaClusterWatermark>();
        string? cached = null;
        HaClusterWatermark? floor = null;
        var native = DispatchProxy.Create<IEnvelopeNativeClient, HaNativeProxy>();
        ((HaNativeProxy)(object)native).Dispatch = input =>
        {
            var cmd = EnvelopeHaProtocol.Element(input);
            var op = cmd.GetProperty("op").GetString();
            if (op == "sign_request") return cmd;
            var config = cmd.GetProperty("config");
            if (op == "verify_config") return config;
            var watermark = cmd.GetProperty("watermark");
            var status = cmd.GetProperty("status");
            if (op != "verify_status" ||
                config.GetProperty("signature").GetString() != current.Signature ||
                status.GetProperty("config_epoch").GetString() != config.GetProperty("config_epoch").GetString() ||
                status.GetProperty("config_epoch").GetString() != watermark.GetProperty("config_epoch").GetString() ||
                status.GetProperty("nonce").GetString() != cmd.GetProperty("nonce").GetString() ||
                watermark.GetProperty("leader_term").GetString() != (floor?.LeaderTerm ?? "0"))
                throw new InvalidDataException("wrong proof or rollback floor");
            return status;
        };
        HttpResponseMessage Ok(object item) => new(HttpStatusCode.OK) { Content = new StringContent(EnvelopeHaProtocol.Serialize(item)) };
        using var http = new HttpClient(new TestHandler((request, _) =>
        {
            var uri = request.RequestUri!;
            if (uri.AbsolutePath.EndsWith("/config"))
            {
                configs.Add(uri.Host);
                if (rejectOrigins && trust.BootstrapUrls.Any(origin => new Uri(origin).Host == uri.Host))
                    throw new HttpRequestException("old bootstrap offline");
                if (replay) return Task.FromResult(Ok(uri.Host == "relay6.test" ? conflict : six));
                if (staleSource && uri.Host == "relay4.test") return Task.FromResult(Ok(four));
                return Task.FromResult(Ok(current));
            }
            if (request.Method == HttpMethod.Post)
            {
                writes.Add(uri.Host);
                return Task.FromResult(Ok(new { accepted = true }));
            }
            probes.Add(uri.Host);
            var member = current.BusinessNodes.SingleOrDefault(node => new Uri(node.PublicUrl).Host == uri.Host)
                ?? throw new HttpRequestException("removed relay");
            var leader = current.BusinessNodes[^1].NodeId;
            var ready = member.NodeId == leader;
            var nonce = Uri.UnescapeDataString(uri.Query[7..]);
            return Task.FromResult(Ok(new HaClusterStatus(2, current.ClusterId, "1", current.ConfigEpoch, member.NodeId,
                member.NodeIncarnation, nonce, ready ? "leader" : "follower", ready ? "normal" : "unavailable", leader,
                $"1{current.ConfigEpoch}", "10", "10", ready, "OK", now.ToString(), (now + 5000).ToString(), ["ha-v2"], "signed")));
        }));
        Task Save(string json, HaClusterWatermark next, CancellationToken token)
        {
            stored.Add(next);
            floor = next;
            cached = json;
            return Task.CompletedTask;
        }
        using (var client = new EnvelopeHaServerClient(native, trust, null, null, Save, http))
        {
            Require((await client.DiscoverAsync()).NodeId == "s3", "initial three-member discovery");
            current = four;
            Require((await client.DiscoverAsync(force: true)).NodeId == "s4", "new fourth relay can lead");
            current = six;
            staleSource = true;
            configs.Clear();
            try { await client.DiscoverAsync(force: true); throw new InvalidOperationException("obsolete proof accepted"); }
            catch (IOException) { }
            Require(client.ActiveBaseUri is null && floor?.ConfigEpoch == "4" && configs.SequenceEqual(["relay4.test"]),
                "unusable old origin must not authorize its removed leader");
            probes.Clear();
            Require((await client.DiscoverAsync(force: true)).NodeId == "s7" &&
                configs.Count == 2 && configs[1] != "relay4.test" && !probes.Contains("relay4.test"),
                "rotate away from a stale source and follow the expanded signed list");
            Require(stored.Where(w => w.ConfigEpoch == "5").All(w => w.ActiveBaseUri != "https://relay4.test/"),
                "removed leader cannot survive the epoch change on disk");
        }
        current = two;
        rejectOrigins = true;
        probes.Clear();
        configs.Clear();
        using (var client = new EnvelopeHaServerClient(native, trust, cached, floor, Save, http))
        {
            Require((await client.DiscoverAsync()).NodeId == "s6" && configs.Contains("relay5.test") &&
                probes.SequenceEqual(["relay5.test", "relay6.test"]), "warm restart must recover with every original bootstrap offline");
            replay = true;
            configs.Clear();
            probes.Clear();
            Require((await client.DiscoverAsync(force: true)).NodeId == "s6" && floor?.ConfigEpoch == "6" &&
                configs.Contains("relay6.test") && configs.Contains("relay5.test") &&
                probes.SequenceEqual(["relay6.test"]) && cached == EnvelopeHaProtocol.Serialize(two),
                "reject a same-epoch conflict and an older signed list before using cached trusted members");
            await client.SendAsync("v2/envelopes", "store_envelope", new { id = "stable" }, "{}", "sender", "operation");
            Require(writes.SequenceEqual(["relay6.test"]), "only the current verified leader may receive business traffic");
        }
        probes.Clear();
        using var rolledBack = new EnvelopeHaServerClient(native, trust, EnvelopeHaProtocol.Serialize(six), floor, Save, http);
        try { await rolledBack.DiscoverAsync(); throw new InvalidOperationException("stale disk cache accepted"); }
        catch (IOException) { }
        Require(probes.Count == 0 && rolledBack.ActiveBaseUri is null, "reject a cached list below the persisted epoch");
    }

    private static async Task VerifyThreeNodeFailoverAsync()
    {
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var old = new HaClusterConfig(2, "cluster", "1", "2",
            [new("s1", "https://one.test", "key1", "disk1"), new("s2", "https://two.test", "key2", "disk2")],
            ["q", "s1", "s2"], (now - 1000).ToString(), (now + 60000).ToString(), "old");
        var config = old with { ConfigEpoch = "3", Signature = "new",
            BusinessNodes = [.. old.BusinessNodes, new("s3", "https://three.test", "key3", "disk3")] };
        var leader = "s3";
        var writes = new List<(string Host, string Operation, string Body)>();
        var saved = new HaClusterWatermark("cluster", "1", "2", "41");
        var native = DispatchProxy.Create<IEnvelopeNativeClient, HaNativeProxy>();
        ((HaNativeProxy)(object)native).Dispatch = input =>
        {
            var command = EnvelopeHaProtocol.Element(input);
            switch (command.GetProperty("op").GetString())
            {
                case "verify_config": return command.GetProperty("config");
                case "sign_request": return command;
                case "verify_status":
                    var floor = command.GetProperty("watermark");
                    var status = command.GetProperty("status");
                    Require(floor.GetProperty("config_epoch").GetString() == "3" &&
                        floor.GetProperty("leader_term").GetString() == saved.LeaderTerm &&
                        status.GetProperty("nonce").GetString() == command.GetProperty("nonce").GetString(),
                        "membership migration must preserve the term and challenge");
                    return status;
                default: throw new InvalidDataException("unexpected operation");
            }
        };
        HttpResponseMessage Ok(object item) => new(HttpStatusCode.OK) { Content = new StringContent(EnvelopeHaProtocol.Serialize(item)) };
        using var http = new HttpClient(new TestHandler(async (request, token) =>
        {
            var uri = request.RequestUri!;
            var node = config.BusinessNodes.Single(item => new Uri(item.PublicUrl).Host == uri.Host);
            if (request.Method == HttpMethod.Post)
            {
                var command = EnvelopeHaProtocol.Element(await request.Content!.ReadAsStringAsync(token));
                writes.Add((uri.Host, command.GetProperty("auth").GetProperty("operation_id").GetString()!,
                    command.GetProperty("body_b64").GetString()!));
                if (writes.Count > 1) return Ok(new { accepted = true });
                leader = "s2";
                return new HttpResponseMessage(HttpStatusCode.BadGateway) { Content = new StringContent("") };
            }
            if (node.NodeId == "s1" || (node.NodeId == "s3" && leader == "s2"))
                throw new HttpRequestException("tunnel down");
            if (uri.AbsolutePath.EndsWith("/config")) return Ok(config);
            var ready = node.NodeId == leader;
            return Ok(new HaClusterStatus(2, "cluster", "1", "3", node.NodeId, node.NodeIncarnation,
                Uri.UnescapeDataString(uri.Query[7..]), ready ? "leader" : "follower", ready ? "normal" : "unavailable",
                leader, leader == "s3" ? "42" : "43", "73", "73", ready, "OK", now.ToString(), (now + 5000).ToString(), ["ha-v2"], "verified"));
        }));
        using var client = new EnvelopeHaServerClient(native, new("admin", ["https://one.test/"], "cluster"),
            EnvelopeHaProtocol.Serialize(old), saved, (_, next, _) => { saved = next; return Task.CompletedTask; }, http);
        var first = await client.DiscoverAsync();
        Require(first.NodeId == "s3" && saved is { ConfigEpoch: "3", LeaderTerm: "42" }, "warm upgrade to third node");
        await client.SendAsync("v2/envelopes", "store_envelope", new { id = "fixed" }, "{}", "sender", "fixed-op");
        Require(saved.LeaderTerm == "43" && client.ActiveBaseUri?.Host == "two.test" && writes.Count == 2 &&
            writes[0] == ("three.test", "fixed-op", writes[1].Body) && writes[1] == ("two.test", "fixed-op", writes[0].Body),
            "proxy failure must rediscover the new leader without changing the operation");
    }

    private static async Task VerifyConcurrentDiscoveryAsync()
    {
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var config = new HaClusterConfig(2, "test-cluster", "1", "1",
            [new("S1", "https://primary.test/", "key1", "disk1"), new("S2", "https://backup.test/", "key2", "disk2")],
            ["Q", "S1", "S2"], (now - 1000).ToString(), (now + 60000).ToString(), "mock-verified-config");
        var gate = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var configRequests = 0; var statusRequests = 0; var persisted = 0;
        var fake = DispatchProxy.Create<IEnvelopeNativeClient, HaNativeProxy>();
        ((HaNativeProxy)(object)fake).Dispatch = input =>
        {
            var command = EnvelopeHaProtocol.Element(input);
            if (command.GetProperty("op").GetString() == "verify_config") return command.GetProperty("config");
            var status = command.GetProperty("status");
            Require(status.GetProperty("nonce").GetString() == command.GetProperty("nonce").GetString(), "challenge bound in verifier contract");
            return status;
        };
        using var http = new HttpClient(new TestHandler(async (request, token) =>
        {
            string body;
            if (request.RequestUri!.AbsolutePath.EndsWith("config"))
            {
                Interlocked.Increment(ref configRequests);
                await gate.Task.WaitAsync(token);
                body = EnvelopeHaProtocol.Serialize(config);
            }
            else
            {
                Interlocked.Increment(ref statusRequests);
                var leader = request.RequestUri.Host == "backup.test";
                var nonce = Uri.UnescapeDataString(request.RequestUri.Query[7..]);
                body = EnvelopeHaProtocol.Serialize(new HaClusterStatus(2, "test-cluster", "1", "1", leader ? "S2" : "S1",
                    leader ? "disk2" : "disk1", nonce, leader ? "leader" : "follower", leader ? "degraded" : "unavailable",
                    "S2", "10", "42", "42", leader, "", now.ToString(), (now + 5000).ToString(), ["ha-v2"], "mock-verified-status"));
            }
            return new HttpResponseMessage(HttpStatusCode.OK) { Content = new StringContent(body) };
        }));
        using var client = new EnvelopeHaServerClient(fake, new("test-admin", ["https://primary.test/"]), null, null,
            (_, watermark, _) => { persisted++; Require(watermark.LeaderTerm == "10", "durable verified watermark"); return Task.CompletedTask; }, http);
        using var cancelled = new CancellationTokenSource();
        var first = client.DiscoverAsync(cancellationToken: cancelled.Token);
        var second = client.DiscoverAsync();
        cancelled.Cancel();
        try { await first; throw new InvalidOperationException("one caller should cancel"); }
        catch (OperationCanceledException) { }
        gate.SetResult();
        var result = await second;
        Require(result.NodeId == "S2" && client.ActiveBaseUri!.Host == "backup.test", "only verified ready leader selected");
        Require(configRequests == 1 && statusRequests == 2 && persisted == 2, "concurrent callers share discovery and persist before activation");
        using var failureClient = new EnvelopeHaServerClient(fake, new("test-admin", ["https://primary.test/"]), null, null,
            (_, _, _) => throw new IOException("simulated encrypted slot failure"), http);
        try { await failureClient.DiscoverAsync(); throw new InvalidOperationException("failed persistence cannot activate leader"); }
        catch (IOException) { Require(failureClient.ActiveBaseUri is null, "failed watermark save leaves no active endpoint"); }
    }

    private static async Task VerifyDisconnectedDiscoveryAsync()
    {
        foreach (var scenario in new[] { "reset", "triple-reset", "eof", "cold", "single", "auth", "busy", "busy-retry", "invalid",
                     "tls-auth", "unknown-io", "timeout", "config", "follower", "leader", "persist", "second" })
        {
            var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            var config = new HaClusterConfig(2, "offline-test", "1", "1",
                [new("S1", "https://primary.test/", "key1", "disk1"), new("S2", "https://backup.test/", "key2", "disk2")],
                ["Q", "S1", "S2"], (now - 1000).ToString(), (now + 60000).ToString(), "fixture");
            if (scenario == "single") config = config with { BusinessNodes = [config.BusinessNodes[0]] };
            if (scenario == "triple-reset") config = config with {
                BusinessNodes = [.. config.BusinessNodes, new("S3", "https://third.test", "key3", "disk3")] };
            var native = DispatchProxy.Create<IEnvelopeNativeClient, HaNativeProxy>();
            ((HaNativeProxy)(object)native).Dispatch = input =>
            {
                var command = EnvelopeHaProtocol.Element(input);
                if (command.GetProperty("op").GetString() == "verify_config") return command.GetProperty("config");
                if (scenario == "invalid") throw new InvalidDataException("bad status signature");
                return command.GetProperty("status");
            };
            var calls = 0;
            var saved = 0;
            var business = false;
            HttpResponseMessage Ok(object item) => new(HttpStatusCode.OK) { Content = new StringContent(EnvelopeHaProtocol.Serialize(item)) };
            using var http = new HttpClient(new TestHandler((request, _) =>
            {
                calls++;
                var uri = request.RequestUri!;
                business |= request.Method != HttpMethod.Get || uri.AbsolutePath is not ("/v2/cluster/config" or "/v2/cluster/status");
                if (calls == 1)
                {
                    if (scenario == "auth")
                        return Task.FromResult(new HttpResponseMessage(HttpStatusCode.Unauthorized) { Content = new StringContent("{}") });
                    if (scenario is "busy" or "busy-retry")
                    {
                        var busy = new HttpResponseMessage(HttpStatusCode.TooManyRequests) { Content = new StringContent("{}") };
                        busy.Headers.RetryAfter = new(TimeSpan.FromMilliseconds(scenario == "busy" ? 30000 : 1));
                        return Task.FromResult(busy);
                    }
                    if (scenario == "timeout") throw new TaskCanceledException();
                    if (scenario == "tls-auth") throw new HttpRequestException(HttpRequestError.SecureConnectionError, "TLS",
                        new System.Security.Authentication.AuthenticationException("certificate"));
                    if (scenario == "unknown-io") throw new HttpRequestException(HttpRequestError.SecureConnectionError, "TLS", new IOException());
                    if (scenario == "config") return Task.FromResult(Ok(config));
                }
                var primary = uri.Host == "primary.test";
                if (uri.AbsolutePath.EndsWith("/status") &&
                    (primary && scenario is ("invalid" or "follower" or "leader" or "persist") ||
                     scenario == "second" && calls <= 4))
                {
                    var ready = scenario == "leader";
                    return Task.FromResult(Ok(new HaClusterStatus(2, config.ClusterId, "1", "1", primary ? "S1" : "S2",
                        primary ? "disk1" : "disk2", Uri.UnescapeDataString(uri.Query[7..]), ready ? "leader" : "follower",
                        ready ? "normal" : "unavailable", "S1", "1", "1", "1", ready, "OK", now.ToString(),
                        (now + 5000).ToString(), ["ha-v2"], "fixture")));
                }
                if (scenario == "eof") throw new HttpRequestException(HttpRequestError.SecureConnectionError, "TLS",
                    new IOException("Received an unexpected EOF or 0 bytes from the transport stream."));
                throw new HttpRequestException(HttpRequestError.SecureConnectionError, "lost",
                    new IOException("disconnected", new SocketException((int)SocketError.ConnectionReset)));
            }));
            using var client = new EnvelopeHaServerClient(native, new("admin", ["https://primary.test/", "https://backup.test/"]),
                scenario == "cold" ? null : EnvelopeHaProtocol.Serialize(config), null, (_, _, _) =>
                {
                    saved++;
                    if (scenario == "persist") throw new IOException("local storage");
                    return Task.CompletedTask;
                }, http);
            try
            {
                var status = await client.DiscoverAsync();
                Require(scenario == "leader" && status.Ready && saved == 1, $"correct activation ({scenario})");
            }
            catch (IOException error)
            {
                Require(scenario != "leader" && client.ActiveBaseUri is null, $"no unverified activation ({scenario})");
                var offline = error is EnvelopeHaServerClient.DisconnectedException;
                Require(offline == (scenario is "reset" or "triple-reset" or "eof"), $"require all endpoints disconnected ({scenario})");
                if (offline)
                {
                    Require(calls == 2 * config.BusinessNodes.Count && saved == 0, "all config and status reads failed with no write");
                    var start = Environment.TickCount64;
                    var reconnect = new AutomaticSyncDisconnectedException(error);
                    Require(reconnect.DelayMs is >= 1500 and <= 2000 && reconnect.PendingRetryAfter >= start + 5000,
                        "jitter only reduces discovery wait");
                    try { await reconnect.WaitAsync(new CancellationToken(true)); throw new InvalidOperationException("delay ignored cancellation"); }
                    catch (OperationCanceledException) { }
                }
            }
            Require(!business, "discovery cannot submit business requests");
        }
    }

    private static async Task VerifyMailboxWatchAsync(EnvelopeNativeClient native)
    {
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var config = new HaClusterConfig(2, "watch-test", "1", "1",
            [new("S1", "https://relay.test/", "key", "disk")], ["S1", "S2", "Q"],
            (now - 1000).ToString(), (now + 60000).ToString(), "test-config");
        var alice = native.RecoverIdentity("Alice", native.GenerateRecoveryPhrase());
        var bob = native.RecoverIdentity("Bob", native.GenerateRecoveryPhrase());
        var signer = DispatchProxy.Create<IEnvelopeNativeClient, HaNativeProxy>();
        ((HaNativeProxy)(object)signer).Dispatch = input =>
        {
            var command = EnvelopeHaProtocol.Element(input);
            return command.GetProperty("op").GetString() switch
            {
                "verify_config" => command.GetProperty("config"),
                "verify_status" => command.GetProperty("status"),
                "sign_request" => native.HaV2(input),
                _ => throw new NotSupportedException(),
            };
        };
        HttpResponseMessage Reply(string body, HttpStatusCode status = HttpStatusCode.OK) =>
            new(status) { Content = new StringContent(body) };
        HttpResponseMessage Hint(string revision, bool changed = true) =>
            Reply(EnvelopeHaProtocol.Serialize(new { protocol_version = 2, revision, changed }));
        var firstRevision = new string('a', 64);
        var nextRevision = new string('b', 64);
        var leaderTerm = "1";
        var watches = new List<(string Actor, string Revision)>();
        var pending = new TaskCompletionSource<HttpResponseMessage>(TaskCreationOptions.RunContinuationsAsynchronously);
        var nonces = new HashSet<string>();
        var stores = new List<string>();
        var releaseStores = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        using var http = new HttpClient(new TestHandler(async (request, token) =>
        {
            var url = request.RequestUri!;
            Require(url.Host == "relay.test", "mailbox wait cannot switch away from trusted leader");
            if (url.AbsolutePath == "/v2/cluster/config") return Reply(EnvelopeHaProtocol.Serialize(config));
            if (url.AbsolutePath == "/v2/cluster/status")
                return Reply(EnvelopeHaProtocol.Serialize(new HaClusterStatus(2, config.ClusterId, "1", "1",
                    "S1", "disk", Uri.UnescapeDataString(url.Query[7..]), "leader", "normal", "S1", leaderTerm, "1", "1",
                    true, "OK", now.ToString(), (now + 60000).ToString(), ["ha-v2"], "test-status")));
            if (url.AbsolutePath == $"/v2/mailbox/{alice.KeyId}/pull") return Reply("{\"items\":[]}");
            var requestBody = EnvelopeHaProtocol.Element(await request.Content!.ReadAsStringAsync(token));
            var auth = requestBody.GetProperty("auth");
            var actor = auth.GetProperty("actor_id").GetString()!;
            if (url.AbsolutePath == "/v2/envelopes")
            {
                var operation = auth.GetProperty("operation_id").GetString()!;
                Require(nonces.Add(auth.GetProperty("nonce").GetString()!) &&
                    auth.GetProperty("request_kind").GetString() == "store_envelope", "each store uses an independent signed request");
                stores.Add(operation);
                await releaseStores.Task.WaitAsync(token);
                if (operation == "bad") return Reply("{}", HttpStatusCode.Forbidden);
                return Reply(JsonSerializer.Serialize(new { operation }));
            }
            Require(request.Method == HttpMethod.Post && url.AbsolutePath == $"/v2/mailbox/{actor}/wait" &&
                auth.GetProperty("request_kind").GetString() == "pull_mailbox" &&
                !string.IsNullOrEmpty(auth.GetProperty("signature").GetString()) &&
                nonces.Add(auth.GetProperty("nonce").GetString()!) && !requestBody.TryGetProperty("identity_json", out _),
                "signed mailbox hint has a fresh nonce and carries no signing identity");
            var encoded = requestBody.GetProperty("body_b64").GetString()!.Replace('-', '+').Replace('_', '/');
            var bytes = Convert.FromBase64String(encoded.PadRight((encoded.Length + 3) / 4 * 4, '='));
            using var body = JsonDocument.Parse(bytes);
            Require(body.RootElement.GetProperty("wait_ms").GetInt32() == 4500, "bounded mailbox watch");
            watches.Add((actor, body.RootElement.GetProperty("revision").GetString()!));
            return watches.Count switch
            {
                1 => Hint(firstRevision),
                2 => await pending.Task.WaitAsync(token),
                3 => Hint(nextRevision, changed: false),
                4 => Hint(new string('x', 64)),
                5 => Hint(new string('a', 65)),
                6 => Reply("{\"protocol_version\":2,\"changed\":true,\"revision\":\"bad\",\"revision\":\"other\"}"),
                7 => throw new TaskCanceledException("transport timeout"),
                8 => Hint(new string('c', 64)),
                9 => Hint(new string('d', 64)),
                10 => await new TaskCompletionSource<HttpResponseMessage>().Task.WaitAsync(token),
                11 => Reply("{}", HttpStatusCode.NotFound),
                12 => Hint(new string('e', 64)),
                13 => Reply("{}", HttpStatusCode.TooManyRequests),
                14 => Hint(firstRevision),
                _ => throw new InvalidOperationException("unexpected mailbox watch"),
            };
        }));
        var traces = new System.Collections.Concurrent.ConcurrentQueue<(string Stage, int Request, int Status)>();
        EnvelopeHaServerClient Client() => new(signer, new("admin", ["https://relay.test/"]), null, null,
            (_, _, _) => Task.CompletedTask, http)
            { TimingForVerification = (stage, request, status) => traces.Enqueue((stage, request, status)) };
        using var client = Client();
        Task<int> Watch(CancellationToken token = default) => client.TryWatchMailboxAsync(alice.IdentityJson, alice.KeyId, token)!;
        Require(client.TryWatchMailboxAsync(alice.IdentityJson, alice.KeyId, default) is null, "no hint without verified leader");
        await client.DiscoverAsync();
        var attempts = new[] { "first", "bad", "last" }.Select(id => (id, request:
            client.TryStartStore(new { id }, alice.IdentityJson, alice.KeyId, id, default, out _)!)).ToArray();
        Require(stores.Count == 3 && attempts.All(item => !item.request.IsCompleted), "all three signed transfers overlap");
        releaseStores.SetResult();
        foreach (var (id, request) in attempts)
        {
            try
            {
                var response = await client.FinishStoreAsync(request, new { id }, alice.IdentityJson, alice.KeyId, id, default);
                Require(id != "bad" && EnvelopeHaProtocol.Element(response).GetProperty("operation").GetString() == id,
                    "independent responses retain their correct binding");
            }
            catch (EnvelopeHaServerException error) when (id == "bad" && error.StatusCode == HttpStatusCode.Forbidden) { }
        }
        Require(stores.Count == 3, "one definitive failure never resubmits siblings");
        var requests = traces.Where(t => t.Stage == "http_store").Select(t => t.Request).ToArray();
        Require(requests.Distinct().Count() == 3 && requests.All(id => traces.Where(t => t.Request == id)
            .Select(t => t.Stage).SequenceEqual(new[] { "http_store", "http_headers", "http_body", "http_end" })) &&
            traces.Count(t => t.Stage == "http_headers" && t.Status == 403) == 1,
            "one timing record per HTTP milestone, including failed uploads");
        Require(await Watch() <= 100 && watches[0] == (alice.KeyId, ""), "initial revision forces a prompt signed catch-up pull");
        var waiting = Watch();
        Require(!waiting.IsCompleted, "connected idle mailbox parks the HTTP request");
        await client.SendAsync($"v2/mailbox/{alice.KeyId}/pull", "pull_mailbox", new { limit = 50 },
            alice.IdentityJson, alice.KeyId, "manual-pull").WaitAsync(TimeSpan.FromSeconds(2));
        pending.SetResult(Hint(nextRevision));
        Require(await waiting <= 100 && watches[1] == (alice.KeyId, firstRevision), "manual pull coexists with a new revision wakeup");
        for (var index = 2; index < 7; index++)
            Require(await Watch() > 3000 && watches[index] == (alice.KeyId, nextRevision),
                "idle, invalid, duplicate and timeout responses cannot force a spin or advance the hint");
        Require(await Watch() <= 100 && watches[7] == (alice.KeyId, nextRevision), "regular watch recovers after a timeout");
        await client.TryWatchMailboxAsync(bob.IdentityJson, bob.KeyId, default)!;
        Require(watches[8] == (bob.KeyId, ""), "switching a device never reuses the previous actor's revision");
        using var cancellation = new CancellationTokenSource();
        var cancelled = Watch(cancellation.Token);
        cancellation.Cancel();
        try { await cancelled; throw new InvalidOperationException("watch cancellation was swallowed"); }
        catch (OperationCanceledException) { }
        Require(await Watch() > 3000 && client.TryWatchMailboxAsync(alice.IdentityJson, alice.KeyId, default) is null,
            "old servers revert to ordinary polling without repeatedly probing the unsupported endpoint");
        Require(await client.TryWatchMailboxAsync(bob.IdentityJson, bob.KeyId, default)! <= 100 &&
            watches[^1].Actor == bob.KeyId && client.TryWatchMailboxAsync(alice.IdentityJson, alice.KeyId, default) is null,
            "another device can watch immediately without clearing the prior device's cooldown");
        using var busy = Client();
        await busy.DiscoverAsync();
        Require(await busy.TryWatchMailboxAsync(alice.IdentityJson, alice.KeyId, default)! > 3000 &&
            busy.TryWatchMailboxAsync(alice.IdentityJson, alice.KeyId, default) is null,
            "server overload disables the advisory watch during backoff");
        leaderTerm = "2";
        await busy.DiscoverAsync(force: true);
        Require(await busy.TryWatchMailboxAsync(alice.IdentityJson, alice.KeyId, default)! <= 100 &&
            watches[^1] == (alice.KeyId, ""), "a new leader term does not inherit the old wait cooldown");
    }

    private static async Task VerifyBusyDiscoveryAsync()
    {
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var config = new HaClusterConfig(2, "busy-cluster", "1", "1",
            [new("S1", "https://primary.test/", "key1", "disk1")], ["Q", "S1", "S2"],
            (now - 1000).ToString(), (now + 60000).ToString(), "test-config");
        var native = DispatchProxy.Create<IEnvelopeNativeClient, HaNativeProxy>();
        ((HaNativeProxy)(object)native).Dispatch = input =>
        {
            var command = EnvelopeHaProtocol.Element(input);
            return command.GetProperty("op").GetString() switch
            {
                "verify_config" => command.GetProperty("config"),
                "verify_status" => command.GetProperty("status"),
                "sign_request" => command,
                _ => throw new NotSupportedException(),
            };
        };
        HttpResponseMessage Ok(string body) => new(HttpStatusCode.OK) { Content = new StringContent(body) };
        HttpResponseMessage Busy(int seconds = 1)
        {
            var response = new HttpResponseMessage(HttpStatusCode.TooManyRequests)
                { Content = new StringContent("{\"code\":\"RATE_LIMITED\",\"reason\":\"SERVER_BUSY\"}") };
            response.Headers.RetryAfter = new(TimeSpan.FromSeconds(seconds));
            return response;
        }
        HttpResponseMessage Leader(HttpRequestMessage request)
        {
            var time = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            var nonce = Uri.UnescapeDataString(request.RequestUri!.Query[7..]);
            return Ok(EnvelopeHaProtocol.Serialize(new HaClusterStatus(2, config.ClusterId, "1", "1", "S1", "disk1",
                nonce, "leader", "normal", "S1", "1", "1", "1", true, "OK", time.ToString(),
                (time + 5000).ToString(), ["account-devices","intro"], "test-status")));
        }
        var lookups = 0;
        var calls = 0; var businessCalls = 0; var configCalls = 0; var persisted = 0;
        var signed = new List<JsonElement>();
        using var http = new HttpClient(new TestHandler(async (request, token) =>
        {
            if (request.Method == HttpMethod.Post)
            {
                signed.Add(EnvelopeHaProtocol.Element(await request.Content!.ReadAsStringAsync(token)));
                if (request.RequestUri!.AbsolutePath.EndsWith("/devices/lookup"))
                {
                    lookups++;
                    var unavailable = new HttpResponseMessage(HttpStatusCode.ServiceUnavailable)
                        { Content = new StringContent("<html>retry later</html>") };
                    unavailable.Headers.RetryAfter = new(TimeSpan.FromSeconds(30));
                    return unavailable;
                }
                return ++businessCalls == 1 ? Busy() : Ok("{\"status\":\"ok\"}");
            }
            if (request.RequestUri!.AbsolutePath.EndsWith("config")) { configCalls++; return Ok(EnvelopeHaProtocol.Serialize(config)); }
            return ++calls == 1 ? Busy() : Leader(request);
        }));
        using var client = new EnvelopeHaServerClient(native, new("admin", ["https://primary.test/"]), null, null,
            (_, _, _) => { persisted++; return Task.CompletedTask; }, http);
        var result = await client.SendAsync("v2/intro-sessions/test", "intro_publish", new { session_id = "test" }, "{}", "actor", "stable-operation");
        Require(result.Contains("ok") && calls == 2 && persisted == 1, "temporary discovery overload recovers with verified persisted leader");
        Require(businessCalls == 2 && configCalls == 1, "business busy retries once without a discovery storm");
        Require(signed[0].GetProperty("auth").GetProperty("operation_id").GetString() == "stable-operation" &&
            signed[1].GetProperty("auth").GetProperty("operation_id").GetString() == "stable-operation" &&
            signed[0].GetProperty("body_b64").GetString() == signed[1].GetProperty("body_b64").GetString(),
            "busy retry preserves idempotent operation and exact body");

        Task<string> Lookup() => client.SendAsync("v2/accounts/devices/lookup", "lookup_device_roster",
            new { device_key_id = "peer" }, "{}", "actor", Guid.NewGuid().ToString("N"));
        try { await Lookup(); throw new InvalidOperationException("503 accepted"); }
        catch (EnvelopeHaServerException ex)
        {
            Require(ex.StatusCode == HttpStatusCode.ServiceUnavailable && ex.RetryAfter == TimeSpan.FromSeconds(30)
                && !ex.CanRediscover, "503 Retry-After takes precedence over roster rediscovery");
        }
        try { await Lookup(); throw new InvalidOperationException("cooldown bypassed"); }
        catch (IOException ex) when (ex is not EnvelopeHaServerException) { }
        var allowed = await client.SendAsync("v2/intro-sessions/test", "intro_publish",
            new { session_id = "next" }, "{}", "actor", "next-operation");
        Require(lookups == 1 && allowed.Contains("ok") && businessCalls == 3 && configCalls == 1,
            "cooldown spans roster requests only");

        foreach (var seconds in new[] { 1, 30 })
        {
            var stores = new List<JsonElement>();
            var elapsed = new System.Diagnostics.Stopwatch();
            using var storeHttp = new HttpClient(new TestHandler(async (request, token) =>
            {
                if (request.Method == HttpMethod.Get)
                    return request.RequestUri!.AbsolutePath.EndsWith("config")
                        ? Ok(EnvelopeHaProtocol.Serialize(config)) : Leader(request);
                stores.Add(EnvelopeHaProtocol.Element(await request.Content!.ReadAsStringAsync(token)));
                if (stores.Count > 1)
                {
                    elapsed.Stop();
                    return Ok("{}");
                }
                var unavailable = new HttpResponseMessage(HttpStatusCode.ServiceUnavailable)
                    { Content = new StringContent("{\"code\":\"REPLICA_UNAVAILABLE\"}") };
                unavailable.Headers.RetryAfter = new(TimeSpan.FromSeconds(seconds));
                elapsed.Start();
                return unavailable;
            }));
            using var storeClient = new EnvelopeHaServerClient(native, new("admin", ["https://primary.test/"]),
                null, null, (_, _, _) => Task.CompletedTask, storeHttp);
            try
            {
                await storeClient.SendAsync("v2/envelopes", "store_envelope", new { sample = 1 },
                    "{}", "actor", "store-retry");
                Require(seconds == 1 && stores.Count == 2 && elapsed.ElapsedMilliseconds >= 990 &&
                    stores[0].GetProperty("body_b64").GetString() == stores[1].GetProperty("body_b64").GetString() &&
                    stores[1].GetProperty("auth").GetProperty("operation_id").GetString() == "store-retry", "replica retry deadline and body");
            }
            catch (EnvelopeHaServerException ex)
            {
                Require(seconds == 30 && ex.RetryAfter == TimeSpan.FromSeconds(30) && stores.Count == 1,
                    "long replica backoff must not rediscover immediately");
            }
        }

        var rejected = 0;
        using var busyHttp = new HttpClient(new TestHandler((request, _) => Task.FromResult(
            request.RequestUri!.AbsolutePath.EndsWith("config") ? Ok(EnvelopeHaProtocol.Serialize(config)) : Reject())));
        HttpResponseMessage Reject() { rejected++; return Busy(); }
        using var busyClient = new EnvelopeHaServerClient(native, new("admin", ["https://primary.test/"]), null, null,
            (_, _, _) => throw new InvalidOperationException("busy response cannot persist a leader"), busyHttp);
        try { await busyClient.DiscoverAsync(); throw new InvalidOperationException("persistent busy must fail"); }
        catch (IOException error)
        {
            Require(error.Message.Contains("429") && busyClient.State == HaConnectionState.Suspect &&
                busyClient.ActiveBaseUri is null && rejected == 2, "overload is bounded and never misreported as quorum loss");
        }

        var longRetryCalls = 0;
        using var longHttp = new HttpClient(new TestHandler((request, _) => Task.FromResult(
            request.RequestUri!.AbsolutePath.EndsWith("config") ? Ok(EnvelopeHaProtocol.Serialize(config)) : LongBusy())));
        HttpResponseMessage LongBusy() { longRetryCalls++; return Busy(30); }
        using var longClient = new EnvelopeHaServerClient(native, new("admin", ["https://primary.test/"]), null, null,
            (_, _, _) => Task.CompletedTask, longHttp);
        try { await longClient.DiscoverAsync(); throw new InvalidOperationException("long backoff must return promptly"); }
        catch (IOException) { Require(longRetryCalls == 1, "do not retry before server Retry-After"); }

        foreach (var scenario in new[] { "short skew", "bad status", "large skew" })
        {
            var verifier = DispatchProxy.Create<IEnvelopeNativeClient, HaNativeProxy>();
            var attempts = new Dictionary<string, List<string>>();
            ((HaNativeProxy)(object)verifier).Dispatch = input =>
            {
                var command = EnvelopeHaProtocol.Element(input);
                if (command.GetProperty("op").GetString() == "verify_config") return command.GetProperty("config");
                var status = command.GetProperty("status");
                var nonce = command.GetProperty("nonce").GetString()!;
                if (!attempts.TryGetValue(nonce, out var seen)) attempts[nonce] = seen = [];
                seen.Add(status.GetRawText());
                if (seen.Count == 1 || scenario != "short skew") throw new EnvelopeNativeException("unverified");
                return status;
            };
            using var skewHttp = new HttpClient(new TestHandler(async (request, _) =>
            {
                if (request.RequestUri!.AbsolutePath.EndsWith("config")) return Ok(EnvelopeHaProtocol.Serialize(config));
                using var response = Leader(request);
                var status = EnvelopeHaProtocol.Deserialize<HaClusterStatus>(await response.Content.ReadAsStringAsync());
                var issued = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() + (scenario == "large skew" ? 4500 : 1010);
                return Ok(EnvelopeHaProtocol.Serialize(status with { IssuedAt = issued.ToString() }));
            }));
            using var skew = new EnvelopeHaServerClient(verifier, new("admin", ["https://primary.test/"]), null, null,
                (_, _, _) => Task.CompletedTask, skewHttp);
            try
            {
                var found = await skew.DiscoverAsync();
                Require(scenario == "short skew" && found.Ready, "only reverified leader may be used");
            }
            catch (IOException) when (scenario != "short skew") { }
            Require(attempts.Count > 0 && attempts.Values.All(v =>
                v.Count == (scenario == "large skew" ? 1 : 2) && v.Distinct().Count() == 1), scenario);
        }

        var readinessCalls = 0;
        using var readinessHttp = new HttpClient(new TestHandler(async (request, _) =>
        {
            if (request.RequestUri!.AbsolutePath.EndsWith("config")) return Ok(EnvelopeHaProtocol.Serialize(config));
            var response = Leader(request);
            if (++readinessCalls == 1)
            {
                var status = EnvelopeHaProtocol.Deserialize<HaClusterStatus>(await response.Content.ReadAsStringAsync());
                response.Dispose();
                return Ok(EnvelopeHaProtocol.Serialize(status with { Ready = false, Mode = "unavailable", CommitIndex = "2" }));
            }
            return response;
        }));
        using var readinessClient = new EnvelopeHaServerClient(native, new("admin", ["https://primary.test/"]), null, null,
            (_, _, _) => Task.CompletedTask, readinessHttp);
        Require((await readinessClient.DiscoverAsync()).Ready && readinessCalls == 2,
            "fresh verification recovers a leader observed between commit and apply");
    }

    private static async Task VerifyLagDiscoveryAsync()
    {
        var pending = new Queue<string>(new[] { "recover", "recover-three", "recovering-peer", "persistent", "cold", "large-gap", "no-lease",
                     "no-leader", "no-quorum", "one-node", "zero-term", "peer-disagrees", "peer-role", "peer-mode",
                     "peer-expires", "leader-expires", "changed-config", "invalid", "busy", "early-busy", "early-invalid",
                     "early-timeout", "early-rollback", "early-degraded", "new-term", "persist-failure" });
        var rescheduled = new HashSet<string>();
        while (pending.TryDequeue(out var scenario))
        {
            var probesSent = 0;
            var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            var config = new HaClusterConfig(2, "lag-test", "1", "1",
                [new("S1", "https://primary.test/", "key1", "disk1"), new("S2", "https://backup.test/", "key2", "disk2")],
                ["Q", "S1", "S2"], (now - 1000).ToString(), (now + 60000).ToString(), "fixture");
            if (scenario == "one-node") config = config with { BusinessNodes = [config.BusinessNodes[0]] };
            if (scenario == "recover-three") config = config with {
                BusinessNodes = [.. config.BusinessNodes, new("S3", "https://third.test", "key3", "disk3")] };
            var traces = new List<string>();
            var nonces = new HashSet<string>();
            var watermarks = new List<string>();
            var configs = 0;
            var primaryReads = 0;
            var challengeChecks = 0;
            var busySent = false;
            var wrongOperation = false;
            var fixture = DispatchProxy.Create<IEnvelopeNativeClient, HaNativeProxy>();
            ((HaNativeProxy)(object)fixture).Dispatch = input =>
            {
                var cmd = EnvelopeHaProtocol.Element(input);
                if (cmd.GetProperty("op").GetString() == "verify_config") return cmd.GetProperty("config");
                var status = cmd.GetProperty("status");
                challengeChecks++;
                if (cmd.GetProperty("op").GetString() != "verify_status" ||
                    status.GetProperty("nonce").GetString() != cmd.GetProperty("nonce").GetString() ||
                    status.GetProperty("node_signature").GetString() == "reject" ||
                    HaSequence.Parse(status.GetProperty("leader_term").GetString()!) <
                    HaSequence.Parse(cmd.GetProperty("watermark").GetProperty("leader_term").GetString()!))
                    throw new InvalidDataException("unverified status");
                return status;
            };
            HttpResponseMessage Ok(object value) => new(HttpStatusCode.OK) { Content = new StringContent(EnvelopeHaProtocol.Serialize(value)) };
            using var http = new HttpClient(new TestHandler(async (request, token) =>
            {
                var uri = request.RequestUri!;
                if (request.Method != HttpMethod.Get || uri.AbsolutePath is not ("/v2/cluster/config" or "/v2/cluster/status"))
                    wrongOperation = true;
                if (uri.AbsolutePath == "/v2/cluster/config")
                {
                    configs++;
                    primaryReads = 0;
                    return Ok(scenario == "changed-config" && configs > 1
                        ? config with { ConfigEpoch = "2", Signature = "updated" } : config);
                }
                var primary = uri.Host == "primary.test";
                var nonce = Uri.UnescapeDataString(uri.Query[7..]);
                var initial = configs == (scenario == "cold" ? 1 : 2);
                var probe = initial && primary && primaryReads != 0;
                if (probe) probesSent++;
                if ((scenario == "busy" && initial && primary && !busySent) || (scenario == "early-busy" && probe))
                {
                    busySent = true;
                    var busy = new HttpResponseMessage(HttpStatusCode.TooManyRequests) { Content = new StringContent("{}") };
                    busy.Headers.RetryAfter = new(TimeSpan.FromMilliseconds(probe ? 30000 : 1));
                    // The short probe must honor a 429 from the headers alone,
                    // even if the body cannot be consumed within its budget.
                    if (probe) busy.Content.Headers.ContentLength = 32 * 1024 * 1024;
                    return busy;
                }
                if (!nonces.Add(nonce)) throw new InvalidOperationException("status challenge reused outside normal busy retry");
                if (primary) primaryReads++;
                if (probe && scenario == "early-timeout") await Task.Delay(Timeout.Infinite, token);
                var lag = initial && !probe || scenario == "persistent" && configs > 1;
                var absent = lag && scenario == "no-leader";
                var moved = scenario == "new-term" && configs >= 3;
                var role = absent ? "recovering" : primary != moved ? "leader" : "follower";
                var term = moved || probe && (scenario is "new-term" or "persist-failure") ? "11" : "10";
                if (scenario == "zero-term") term = "0";
                if (probe && scenario == "early-rollback") term = "9";
                var head = configs == 1 && scenario != "cold" ? "10" : "11";
                var ready = role == "leader" && !lag;
                var applied = lag && primary ? scenario == "large-gap" ? "9" : "10" : head;
                if (lag && !primary && scenario == "peer-role") role = "leader";
                if (lag && !primary && scenario == "recovering-peer") { role = "recovering"; applied = "10"; }
                var mode = ready || lag && !primary && scenario == "peer-mode" ? "normal" : "unavailable";
                if (probe && scenario == "early-degraded") mode = "degraded";
                var reason = absent || lag && scenario == "no-lease" ? "NOT_READY" : "OK";
                if (lag && !primary && scenario == "no-quorum") reason = "NO_QUORUM";
                var invalid = initial && primary && (scenario == "invalid" || scenario == "early-invalid" && probe);
                var issued = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
                var expires = issued + (lag && scenario == (primary ? "leader-expires" : "peer-expires") ? 25 : 5000);
                var member = config.BusinessNodes.Single(node => new Uri(node.PublicUrl).Host == uri.Host);
                var epoch = scenario == "changed-config" && configs > 1 ? "2" : "1";
                return Ok(new HaClusterStatus(2, config.ClusterId, "1", epoch, member.NodeId, member.NodeIncarnation,
                    nonce, role, mode,
                    absent ? null : moved || !primary && scenario == "peer-disagrees" ? "S2" : "S1", term, applied, head,
                    ready, reason, issued.ToString(), expires.ToString(), ["mailbox"], invalid ? "reject" : "test"));
            }));
            using var client = new EnvelopeHaServerClient(fixture, new("admin", ["https://primary.test/"], config.ClusterId),
                null, null, (_, watermark, _) =>
                {
                    if (scenario == "persist-failure" && watermark.LeaderTerm == "11") throw new IOException("slot rejected");
                    watermarks.Add(watermark.LeaderTerm);
                    return Task.CompletedTask;
                }, http) { TimingForVerification = (stage, _, _) => traces.Add(stage) };
            if (scenario != "cold") Require((await client.DiscoverAsync()).Ready, "initial trusted endpoint");
            traces.Clear();
            var timer = System.Diagnostics.Stopwatch.StartNew();
            using var caller = new CancellationTokenSource();
            var work = client.DiscoverAsync(force: true, cancellationToken: caller.Token);
            if (scenario == "recover")
            {
                var shared = client.DiscoverAsync(force: true);
                caller.Cancel();
                try { await work; throw new InvalidOperationException("cancelled caller completed"); }
                catch (OperationCanceledException) { }
                work = shared;
            }
            var failure = scenario is "persistent" or "invalid" or "early-busy" or "early-invalid" or "early-rollback" or "persist-failure";
            try
            {
                var status = await work;
                var endpoint = scenario == "new-term" ? "backup.test" : "primary.test";
                var detail = $"{scenario} sent={probesSent} busy={busySent} configs={configs} " +
                    $"elapsedMs={timer.ElapsedMilliseconds} stages={string.Join(",", traces)}";
                // The early response fixture is never reached if the scheduler
                // consumed the probe budget. Verify the actual fallback first.
                var expectsProbe = scenario is "recover" or "recover-three" or "recovering-peer" or
                    "early-busy" or "early-invalid" or "early-timeout" or "early-rollback" or
                    "early-degraded" or "new-term" or "persist-failure";
                if (expectsProbe && probesSent == 0 && !busySent &&
                    (traces.Contains("discover_early_skipped") || traces.Contains("discover_early_timeout")))
                {
                    Require(status.Ready && client.ActiveBaseUri?.Host == endpoint && configs == 3 &&
                        traces.Count(x => x == "discover_initial") == 1 &&
                        traces.Count(x => x == "discover_retry") == 1 && !traces.Contains("discover_early_ready") &&
                        timer.ElapsedMilliseconds >= 450 && challengeChecks == nonces.Count && !wrongOperation &&
                        watermarks[^1] == (scenario == "new-term" ? "11" : "10"), "failed fallback " + detail);
                    Console.WriteLine("[RECOVERED] " + detail);
                    // A fallback is not evidence of how a received probe response
                    // was handled. Require a fresh fixture to exercise that path.
                    Require(rescheduled.Add(scenario), "early fixture not exercised twice: " + detail);
                    pending.Enqueue(scenario);
                    continue;
                }
                Require(!failure && status.Ready && client.ActiveBaseUri?.Host == endpoint,
                    "unexpected endpoint in " + detail);
            }
            catch (IOException error)
            {
                Require(failure && client.ActiveBaseUri is null, "incorrect discovery failure in " + scenario);
                if (scenario == "early-busy") Require(probesSent == 1 && busySent &&
                    error.InnerException is EnvelopeHaServerException busy &&
                    busy.RetryAfter == TimeSpan.FromSeconds(30), "lost early Retry-After");
            }
            var fast = scenario is "recover" or "recover-three" or "recovering-peer";
            var early = fast || scenario is "persistent" or "early-busy" or "early-invalid" or "early-timeout"
                or "early-rollback" or "early-degraded" or "new-term" or "persist-failure";
            var retry = !failure && !fast || scenario == "persistent";
            Require(traces.Count(x => x == "discover_initial") == 1 &&
                traces.Count(x => x == "discover_early") == (early ? 1 : 0) &&
                traces.Count(x => x == "discover_retry") == (retry ? 1 : 0) &&
                configs == (scenario == "cold" ? 1 : 2) + (retry ? 1 : 0) &&
                challengeChecks == nonces.Count - (scenario == "early-timeout" ? 1 : 0) && !wrongOperation,
                $"unexpected discovery load or challenge count in {scenario}: configs={configs} " +
                $"checked={challengeChecks} unique={nonces.Count} wrongOperation={wrongOperation} " +
                $"elapsedMs={timer.ElapsedMilliseconds} stages={string.Join(",", traces)}");
            if (retry) Require(timer.ElapsedMilliseconds >= 450, "ordinary rediscovery lost its backoff");
            if (fast) Require(traces.Contains("discover_early_ready") && nonces.Count == 2 + config.BusinessNodes.Count &&
                watermarks.SequenceEqual(["10"]), "single early status must use existing durable watermark");
            if (scenario == "no-quorum") Require(traces.Contains("discover_no_quorum"), "no quorum trace absent");
            if (scenario is "leader-expires" or "peer-expires") Require(traces.Contains("discover_early_skipped"),
                "an observation expired during the delay must suppress the extra HTTP request");
            if (scenario == "new-term") Require(watermarks[^1] == "11" && !traces.Contains("discover_early_ready"),
                "rebind under a different term requires fresh full discovery");
            if (scenario == "persistent")
            {
                try { await client.DiscoverAsync(); throw new InvalidOperationException("persistent lag accepted"); }
                catch (IOException) { }
                Require(traces.Count(x => x == "discover_early") == 1 && configs == 5 && nonces.Count == 10,
                    "no repeated probe during persistent unavailability");
            }
        }
        Console.WriteLine("[PASS] Signed status path, one short lag probe, continued unavailability, busy, cancellation and rebinding");
    }

    public class HaNativeProxy : DispatchProxy
    {
        public Func<string, JsonElement> Dispatch { get; set; } = null!;
        public IEnvelopeNativeClient? OtherCalls { get; set; }
        protected override object? Invoke(MethodInfo? targetMethod, object?[]? args) =>
            targetMethod?.Name == nameof(IEnvelopeNativeClient.HaV2) ? Dispatch((string)args![0]!) :
            OtherCalls is not null ? targetMethod!.Invoke(OtherCalls, args) : throw new NotSupportedException();
    }

    internal sealed class TestHandler(Func<HttpRequestMessage, CancellationToken, Task<HttpResponseMessage>> send) : HttpMessageHandler
    { protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken) => send(request, cancellationToken); }

    private static void Require(bool value, string detail)
    { if (!value) throw new InvalidOperationException(detail); }
    private static void ExpectFailure(Action action, string detail)
    {
        try { action(); }
        catch (Exception error) when (error is InvalidDataException or EnvelopeNativeException) { return; }
        throw new InvalidOperationException("Expected rejection: " + detail);
    }
}
