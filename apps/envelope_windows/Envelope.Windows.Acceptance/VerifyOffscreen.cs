#if VERIFY_OFFSCREEN
using System.Net;
using System.Text.Json;
using System.Windows;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;
using Envelope.Windows.Core.Security;
using Envelope.Windows.Services;

namespace Envelope.Windows.Acceptance;

internal static partial class Program
{
    private static void VerifyLocalN3()
    {
        static void Reject(Action action)
        {
            try { action(); }
            catch (InvalidDataException) { return; }
            throw new InvalidOperationException("local_n3_unexpected_route");
        }

        // Exercise selection and endpoint calculation only. Never invoke
        // the socket callback or change the worker environment in this test.
        var first = new Uri("https://127.0.0.1:38443/");
        var second = new Uri("https://127.0.0.1:38444/");
        var third = new Uri("https://127.0.0.1:38447/");
        var last = new Uri("https://127.0.0.1:38546/");
        var trusted = new HashSet<Uri> { first, second };
        if (LocalN3.Callback(null, trusted) is not null || LocalN3.Callback("1", trusted) is null ||
            LocalN3.Callback("1", [first, second, third]) is null ||
            LocalN3.Callback("1", [third, last]) is null)
            throw new InvalidOperationException("local_n3_selection");
        Reject(() => LabRoutes.Parse(JsonSerializer.SerializeToElement(new[] { first, second, first })));
        Reject(() => LabRoutes.Parse(JsonSerializer.SerializeToElement(new[] { first, second, new Uri("https://127.0.0.1:38547/") })));
        foreach (var option in new[] { "", "0", "true", " 1", "1 ", "01" })
            Reject(() => LocalN3.Callback(option, trusted));
        Reject(() => LocalN3.Callback("1", [first]));
        Reject(() => LocalN3.Callback("1", [first, new Uri("https://127.0.0.1:38446/")]));
        Reject(() => LocalN3.Callback("1", [first, new Uri("https://localhost:38444/")]));
        Reject(() => LocalN3.Callback("1", [first, new Uri("http://127.0.0.1:38444/")]));
        foreach (var (origin, port) in new[] { (first, 38445), (second, 38446), (third, 38547), (last, 38646) })
        {
            var uri = new Uri(origin, "v2/cluster/status?nonce=offline");
            var destination = new DnsEndPoint(origin.Host, origin.Port);
            var resolved = LocalN3.Endpoint(destination, uri);
            if (!resolved.Address.Equals(IPAddress.Loopback) || resolved.Port != port || uri.Port != origin.Port)
                throw new InvalidOperationException("local_n3_mapping");
            Reject(() => LocalN3.Endpoint(new DnsEndPoint("localhost", origin.Port), uri));
            Reject(() => LocalN3.Endpoint(new DnsEndPoint("::1", origin.Port), uri));
            Reject(() => LocalN3.Endpoint(destination, new Uri($"http://127.0.0.1:{origin.Port}/")));
            Reject(() => LocalN3.Endpoint(destination, new Uri($"https://user@127.0.0.1:{origin.Port}/")));
            Reject(() => LocalN3.Endpoint(destination, origin == first ? second : first));
            Reject(() => LocalN3.Endpoint(destination, null));
        }
        foreach (var port in new[] { 443, 38442, 38445, 38446, 38547, 38646 })
            Reject(() => LocalN3.Endpoint(new DnsEndPoint("127.0.0.1", port), new Uri($"https://127.0.0.1:{port}/")));
    }

    private static void VerifySizeProfile(JsonElement profile, int expectedBytes)
    {
        static long Number(JsonElement row, string key) => row.GetProperty(key).GetInt64();
        static void Check(JsonElement row, int plaintextBytes)
        {
            if (row.EnumerateObject().Count() != 32 ||
                row.EnumerateObject().Any(field => field.Value.ValueKind != JsonValueKind.Number ||
                    !field.Value.TryGetInt64(out var value) || value < 0) ||
                Number(row, "profile_version") != 1 || Number(row, "nested_in_parent") != 1 ||
                Number(row, "plaintext_bytes") != plaintextBytes ||
                Number(row, "profiled_bytes") != Number(row, "messages_bytes") + Number(row, "pending_envelopes_bytes")
                    + Number(row, "recipient_result_outbox_bytes") + Number(row, "applied_events_bytes") ||
                Number(row, "profiled_bytes") >= plaintextBytes)
                throw new InvalidOperationException("size_profile_integrity");
        }

        // The preceding real save in this small offscreen fixture is below
        // the allocation hint cap. The live scanner never uses the hint.
        Check(profile, expectedBytes);
        if (Number(profile, "messages_count") < 16 || Number(profile, "message_ciphertext_count") == 0 ||
            Number(profile, "outbox_signed_result_count") == 0)
            throw new InvalidOperationException("size_profile_readback");

        // Exercise exact escaped and unescaped token lengths without creating
        // another copy of a real state. Names inside the map must never escape.
        ReadOnlySpan<byte> input = """
            {
              "messages":[{"opaqueEnvelopeBase64":"AQID","verifiedRecipientResultJson":"[\"明\"]"}],
              "pendingEnvelopes":[{"envelopeBase64":"AQID","recipientContactJson":"same"},
                {"envelopeBase64":"","recipientContactJson":"same","ha":{"operationId":"test","senderKeyId":"test",
                  "envelopeSha256":"test","notAfterUnixMs":1000,"commitReceiptJson":"abc",
                  "recipientResultJson":"Ω","expiryReceiptJson":"\u0410"}}],
              "recipientResultOutbox":[{"signedResultJson":"abcd"}],
              "multiDeviceAccount":{"rootIdentityJson":"private-canary","appliedEvents":{"map-canary":"v"}}
            }
            """u8;
        var fixture = JsonSerializer.Deserialize<InspectSnapshot>(input, new JsonSerializerOptions(JsonSerializerDefaults.Web))!;
        var sample = JsonSerializer.SerializeToElement(fixture.Profile);
        Check(sample, input.Length);
        if (sample.GetRawText().Contains("canary", StringComparison.Ordinal) ||
            Number(sample, "message_verified_results_bytes") != 11 ||
            Number(sample, "pending_ciphertext_count") != 1 || Number(sample, "pending_ciphertext_in_messages_bytes") != 6 ||
            Number(sample, "pending_contact_bytes") != 12 || Number(sample, "pending_repeated_contact_bytes") != 6 ||
            Number(sample, "pending_commit_receipt_bytes") != 5 || Number(sample, "pending_recipient_result_bytes") != 4 ||
            Number(sample, "pending_expiry_receipt_bytes") != 8 || Number(sample, "outbox_signed_result_bytes") != 6 ||
            Number(sample, "applied_events_count") != 1 || Number(sample, "applied_events_bytes") != 18)
            throw new InvalidOperationException("size_profile_lengths");
    }

    // Compiled only with -p:VerifyOffscreen=true. Two disposable identities and
    // an in-memory directory exercise the real sender, receiver and rendering
    // without opening an HTTP socket or reading any acceptance fixture.
    private static async Task VerifyOffscreenAsync(EnvelopeNativeClient native)
    {
        _stage = "test_local_n3";
        VerifyLocalN3();
        _stage = "test_clock";
        var clockStart = ReadClockProbe("clock-start");
        var paths = new EnvelopePaths(Path.Combine(_root, "profile"), Path.Combine(_root, "private"));
        paths.EnsureCreated();
        using var vaultA = new WindowsSecureStore(Path.Combine(paths.PrivateRoot, "alice"));
        using var vaultB = new WindowsSecureStore(Path.Combine(paths.PrivateRoot, "bob"));
        await using var timing = new LabTimingLog(_root);
        vaultA.SaveTimingForVerification = timing.RecordSave;
        var records = new Observation(new SecureClientStateStore(vaultA), timing);
        var diagnostics = new DiagnosticLogService(paths.Logs);
        var a = new EnvelopeClientEngine(native, records, paths, diagnostics, null, null, null)
            { TimingForVerification = timing.Record };
        a.DeviceSendPhaseForVerification = records.RecordPhase;
        await using var b = new EnvelopeClientEngine(native, new SecureClientStateStore(vaultB), paths, diagnostics, null, null, null);
        var guard = new AppPasscodeGuard(new AppPasscodeStore(vaultA));
        _stage = "test_accounts";
        var engines = new[] { a, b };
        void Configure(EnvelopeClientEngine engine)
        {
            engine.DeviceRosterPublishForVerification = (_, _, _, _) => Task.FromResult(JsonSerializer.SerializeToElement(
                new { protocol_version = 2, status = "replicated", commit_index = "1", object_version = "1" }));
            engine.DeviceRosterLookupForVerification = (key, device, _) =>
            {
                var match = engines.Single(e => (device ? e.State.Identity!.KeyId : e.State.MultiDeviceAccount!.AccountKeyId) == key);
                return Task.FromResult(JsonSerializer.SerializeToElement(new
                {
                    roster = JsonSerializer.Deserialize<JsonElement>(match.State.MultiDeviceAccount!.OwnRosterJson), object_version = "1",
                }));
            };
            engine.DeviceEnvelopeDeliveryForVerification = async (_, _) =>
            {
                await Task.Delay(175);
                return new DeliveryResult("offline-only", Core.Domain.DeliveryState.Pending, "fixture");
            };
        }
        foreach (var engine in engines)
        {
            await engine.InitializeAsync();
            await engine.CreateMultiDeviceAccountAsync(engine == a ? "Alice" : "Bob");
            Configure(engine);
        }
        var peer = (await a.ImportContactAsync(b.ExportOwnContactJson())).KeyId;
        var owner = (await b.ImportContactAsync(a.ExportOwnContactJson())).KeyId;
        var lastEnvelope = "";
        var early = false;
        await using (var workspace = new EnvelopeUiService(a, paths, diagnostics, new LocalUnlockCoordinator(guard), guard,
            error => _sendError = ErrorClass(error)))
        {
            _stage = "test_render";
            var probe = new ChatProbe(workspace, records, peer);
            await probe.InitializeAsync();
            _stage = "test_send";
            if (!ClaimSend("offline")) throw new InvalidOperationException();
            var sent = JsonSerializer.SerializeToElement(await probe.SendAsync("offline", "LAB-offline-send", peer));
            if (_sendError != null || !sent.GetProperty("ok").GetBoolean() ||
                sent.GetProperty("feedback_ms").ValueKind != JsonValueKind.Number) throw new InvalidOperationException();
            _stage = "test_receive";
            using var rendered = new ManualResetEventSlim();
            // The first receive must reach the actual WPF list while the sync
            // thread still owns the engine gate, before it can post any ACK.
            void HoldGate(object? _, EventArgs args) => early = rendered.Wait(TimeSpan.FromSeconds(5));
            probe.ReceivedRendered += rendered.Set;
            a.InboxCommitted += HoldGate;
            for (var i = 0; i < 12; i++)
            {
                var next = await b.SendTextAsync(owner, $"LAB-offline-receive-{i}");
                lastEnvelope = next.OpaqueEnvelopeBase64;
                await Task.Run(() => a.ImportEnvelopeAsync(next.OpaqueEnvelopeBase64, b.State.Identity!.KeyId));
                if (i == 0)
                {
                    a.InboxCommitted -= HoldGate;
                    probe.ReceivedRendered -= rendered.Set;
                    if (!early) throw new InvalidOperationException("render_blocked_on_engine");
                }
            }
            _stage = "test_late_ack";
            await Task.Delay(2150);
            var before = ReadEvents();
            if (before.Count(row => row.GetProperty("type").GetString() == "visible") != 12 ||
                before.Any(row => row.GetProperty("type").GetString() == "receive"))
                throw new InvalidOperationException("premature_receipt");
            // Simulate a late replica confirmation in the isolated offline
            // store. Sign the actual result for this disposable test envelope.
            var state = await new SecureClientStateStore(vaultA).LoadAsync();
            var descriptor = state.RecipientResultOutbox[0];
            var result = new HaRecipientResult(2, descriptor.SenderKeyId, descriptor.RecipientKeyId,
                descriptor.EnvelopeId, descriptor.EnvelopeSha256, "delivered", "",
                EnvelopeHaProtocol.Decimal(descriptor.ReceivedAtUnixMs), descriptor.ResultId, descriptor.ResultSequence, "");
            var signed = new EnvelopeHaProtocol(native).SignResult(state.Identity!.IdentityJson, result);
            state.RecipientResultOutbox[0] = descriptor with { SignedResultJson = signed, Replicated = true, LastSentAtUnixMs = Now };
            await records.SaveAsync(state);
            probe.PublishAcknowledged();
            await records.SaveAsync(state);
            probe.PublishAcknowledged();
            var late = ReadEvents().Single(row => row.GetProperty("type").GetString() == "receive");
            if (late.GetProperty("ack_ms").GetInt64() - late.GetProperty("visible_ms").GetInt64() < 2000 ||
                late.GetProperty("ack_mono_ms").GetInt64() - late.GetProperty("visible_mono_ms").GetInt64() < 2000)
                throw new InvalidOperationException("late_ack_missing");
            probe.FlushReceipts();
        }
        _stage = "test_restart";
        var resumed = new Observation(new SecureClientStateStore(vaultA), timing);
        var client = new EnvelopeClientEngine(native, resumed, paths, diagnostics, null, null, null)
            { TimingForVerification = timing.Record };
        client.DeviceSendPhaseForVerification = resumed.RecordPhase;
        engines[0] = client;
        Configure(client);
        await using var second = new EnvelopeUiService(client, paths, diagnostics, new LocalUnlockCoordinator(guard), guard,
            error => _sendError = ErrorClass(error));
        var continuation = new ChatProbe(second, resumed, peer);
        await continuation.InitializeAsync();
        if (ClaimSend("offline") || !(await client.ImportEnvelopeAsync(lastEnvelope, b.State.Identity!.KeyId)).Duplicate)
            throw new InvalidOperationException("replay");
        _stage = "test_same_text";
        foreach (var id in new[] { "repeat1", "repeat2" })
        {
            if (!ClaimSend(id)) throw new InvalidOperationException();
            var repeat = JsonSerializer.SerializeToElement(await continuation.SendAsync(id, "LAB-offline-send", peer));
            var stages = repeat.GetProperty("stages").EnumerateArray().Select(e => e.GetProperty("stage").GetString()).ToArray();
            if (!repeat.GetProperty("ok").GetBoolean() ||
                !stages.SequenceEqual(new[] { "engine", "own_roster", "contacts", "peer_roster", "save", "counters",
                    "sealed", "save", "staged", "save", "target" }))
                throw new InvalidOperationException("send_stages");
        }
        _stage = "test_inspect";
        var fresh = await b.SendTextAsync(owner, "LAB-offline-receive-new");
        await client.ImportEnvelopeAsync(fresh.OpaqueEnvelopeBase64, b.State.Identity!.KeyId);
        await Task.Delay(350);
        continuation.FlushReceipts();
        var audit = JsonSerializer.SerializeToElement(await resumed.InspectAsync("audit", vaultA));
        VerifySizeProfile(audit.GetProperty("size_profile"), vaultA.ClientStateBufferHint);
        Output("audit", audit);
        var events = ReadEvents();
        _stage = "test_monotonic_events";
        var clockEnd = ReadClockProbe("clock-end");
        if (clockStart < 0 || clockEnd <= clockStart ||
            events.Any(row => row.GetProperty("mono_session").GetString() != SessionId ||
                row.GetProperty("session_id").GetString() != SessionId ||
                row.GetProperty("surface").GetString() != "wpf_offscreen" ||
                row.EnumerateObject().Any(field => field.Name.EndsWith("_mono_ms", StringComparison.Ordinal) &&
                    field.Value.ValueKind != JsonValueKind.Null &&
                    (field.Value.GetInt64() < clockStart || field.Value.GetInt64() > clockEnd))))
            throw new InvalidOperationException("event_clock_session");
        var sends = events.Where(row => row.GetProperty("type").GetString() == "send").ToArray();
        if (sends.Length != 3 || sends.Any(row =>
            row.GetProperty("feedback_ms").ValueKind != row.GetProperty("feedback_mono_ms").ValueKind ||
            row.GetProperty("click_mono_ms").GetInt64() > row.GetProperty("queued_mono_ms").GetInt64() ||
            row.GetProperty("feedback_mono_ms") is { ValueKind: JsonValueKind.Number } feedback &&
                row.GetProperty("click_mono_ms").GetInt64() > feedback.GetInt64()))
            throw new InvalidOperationException("send_clock");
        var received = events.Count(entry => entry.GetProperty("type").GetString() == "receive");
        var visible = events.Where(entry => entry.GetProperty("type").GetString() == "visible").ToArray();
        var rows = events.Where(entry => entry.GetProperty("type").GetString() == "receive").ToArray();
        var paired = visible.Length == 13 && visible.All(first => rows.Count(last =>
            last.GetProperty("envelope_id").GetString() == first.GetProperty("envelope_id").GetString() &&
            last.GetProperty("visible_ms").GetInt64() == first.GetProperty("visible_ms").GetInt64() &&
            last.GetProperty("visible_mono_ms").GetInt64() == first.GetProperty("visible_mono_ms").GetInt64() &&
            last.GetProperty("stored_mono_ms").GetInt64() == first.GetProperty("stored_mono_ms").GetInt64() &&
            first.GetProperty("visible_mono_ms").GetInt64() >= first.GetProperty("stored_mono_ms").GetInt64() &&
            last.GetProperty("ack_mono_ms").ValueKind == last.GetProperty("ack_ms").ValueKind &&
            last.GetProperty("stored_ms").GetInt64() == first.GetProperty("stored_ms").GetInt64()) == 1) &&
            rows.Count(row => row.GetProperty("ack_ms").ValueKind == JsonValueKind.Null) == 12;
        var distinct = events.Select(entry => entry.GetProperty("logical_message_id").GetString()).Distinct().Count();
        var verified = audit.GetProperty("preexisting_count").GetInt32() == 13 &&
            audit.GetProperty("message_count").GetInt32() == 16 &&
            audit.GetProperty("duplicate_envelopes").GetInt32() == 0 && audit.GetProperty("duplicate_logical_messages").GetInt32() == 0;
        Output("ready", new { ok = verified && paired && distinct == 16 && received == 13 && Application.Current.Windows.Count == 0,
            visible = visible.Length, late_ack_ok = paired, mono_session = SessionId, monotonic_ok = paired,
            received, rendered_before_gate_release = early, restart_audit_ok = verified,
            windows = Application.Current.Windows.Count, offline_test = true });
    }

    private static long ReadClockProbe(string id)
    {
        OutputClock(id);
        var probe = Read(Path.Combine(_root, "out", id + ".json"));
        if (!probe.GetProperty("ok").GetBoolean() || probe.GetProperty("id").GetString() != id ||
            probe.GetProperty("now_ms").GetInt64() <= 0 || probe.GetProperty("pid").GetInt32() != Environment.ProcessId ||
            probe.GetProperty("surface").GetString() != "wpf_offscreen" ||
            probe.GetProperty("mono_session").GetString() != SessionId || probe.GetProperty("session_id").GetString() != SessionId ||
            SessionId.Length != 32 || !SessionId.All(char.IsAsciiHexDigitLower))
            throw new InvalidOperationException("clock_probe");
        return probe.GetProperty("mono_ms").GetInt64();
    }

    private static JsonElement[] ReadEvents() => File.ReadAllLines(Path.Combine(_root, "events.jsonl"))
        .Select(line => JsonSerializer.Deserialize<JsonElement>(line)).ToArray();
}
#endif
