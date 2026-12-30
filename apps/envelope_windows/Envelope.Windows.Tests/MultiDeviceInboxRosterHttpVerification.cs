using System.Net;
using System.Reflection;
using System.Runtime.ExceptionServices;
using System.Text.Json;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;

namespace Envelope.Windows.Tests;

internal static partial class MultiDeviceAccountVerification
{
    // Observe the return of the REAL native verifier, not the time at which
    // an HTTP response becomes available. Do not replace its decision.
    public class RosterNativeObserver : HaProtocolVerification.HaNativeProxy
    {
        public Action<JsonElement>? OnVerified { get; set; }
        public Action<JsonElement>? OnRejected { get; set; }

        protected override object? Invoke(MethodInfo? targetMethod, object?[]? args)
        {
            object? result;
            try { result = base.Invoke(targetMethod, args); }
            catch (TargetInvocationException error) when (error.InnerException is { } original)
            {
                if (targetMethod?.Name == nameof(IEnvelopeNativeClient.MultiDevice) && original is EnvelopeNativeException)
                {
                    var command = Element((string)args![0]!);
                    if (command.GetProperty("op").GetString() == "verify_roster")
                        OnRejected?.Invoke(command.GetProperty("roster"));
                }
                ExceptionDispatchInfo.Capture(original).Throw();
                throw;
            }
            if (targetMethod?.Name == nameof(IEnvelopeNativeClient.MultiDevice))
            {
                var command = Element((string)args![0]!);
                if (command.GetProperty("op").GetString() == "verify_roster")
                    OnVerified?.Invoke(command.GetProperty("roster"));
            }
            return result;
        }
    }

    // A header-only decision must not depend on an error body ever arriving.
    // Fail any attempt to consume it even when cancellation hides the read.
    private sealed class StalledRosterContent(Action attempted) : HttpContent
    {
        protected override bool TryComputeLength(out long length) { length = 0; return false; }

        private async Task<Stream> WaitAsync(CancellationToken token)
        {
            attempted();
            await Task.Delay(TimeSpan.FromSeconds(2), token);
            throw new IOException("The test intentionally withholds the roster error body.");
        }

        protected override Task<Stream> CreateContentReadStreamAsync(CancellationToken token) => WaitAsync(token);
        protected override Task<Stream> CreateContentReadStreamAsync() => WaitAsync(default);
        protected override Task SerializeToStreamAsync(Stream stream, TransportContext? context) => WaitAsync(default);
        protected override Task SerializeToStreamAsync(Stream stream, TransportContext? context, CancellationToken token) =>
            WaitAsync(token);
    }

    // Only the network peer is synthetic. The client must use the normal HA
    // request signer, HTTP handler, response parser, native checks and commit.
    private sealed class RosterHttpProbe
    {
        private readonly string _mode;
        private readonly string _sender;
        private readonly string _owner;
        private readonly string _actor;
        private readonly Relay _relay;
        private readonly JsonElement _changed;
        private readonly ulong _version;
        private readonly HashSet<string> _nonces = new(StringComparer.Ordinal);
        private readonly List<string> _operations = [];
        private readonly object _gate = new();
        private readonly TaskCompletionSource[] _peers =
        [
            new(TaskCreationOptions.RunContinuationsAsynchronously),
            new(TaskCreationOptions.RunContinuationsAsynchronously),
        ];
        private int _verified, _active, _peak;
        private bool _rebind;
        private int _afterFailureStatus;
        private string? _failure;
        private readonly TaskCompletionSource _siblingObserved = new(TaskCreationOptions.RunContinuationsAsynchronously);
        private int _headerRequest, _headerCount, _bodyAttempts, _badSignature;
        private bool _checkedStop;
        private bool InvalidFirst => _mode is "invalid-limit" or "invalid-upgrade" or "invalid-leader";
        private bool BlockFirst => InvalidFirst || _mode is "stale-limit" or "stale-upgrade" or "dual-failure";
        public bool StopsSync => BlockFirst || _mode is "first-limit" or "first-upgrade" or "last-limit" or "last-upgrade";
        private HttpStatusCode TerminalStatus => _mode is "invalid-leader" or "dual-failure" ? HttpStatusCode.ServiceUnavailable :
            _mode.EndsWith("-limit", StringComparison.Ordinal) ? HttpStatusCode.TooManyRequests : HttpStatusCode.UpgradeRequired;

        public void Trace(string stage, int request, int status)
        {
            if (!StopsSync) return;
            // Only a real response observed by the HA client unlocks request #1.
            // NOT_LEADER needs the parsed body too. http_end runs after parsing.
            if (stage == "http_headers" && status == (int)TerminalStatus)
            {
                Interlocked.Increment(ref _headerCount);
                Volatile.Write(ref _headerRequest, request);
                if (_mode is not ("invalid-leader" or "dual-failure")) _siblingObserved.TrySetResult();
            }
            if (stage == "http_end" && request > 0 && request == Volatile.Read(ref _headerRequest))
                _siblingObserved.TrySetResult();
        }

        public void Rejected(JsonElement roster)
        {
            if (roster.GetProperty("root_contact").GetProperty("key_id").GetString() == _owner)
                Interlocked.Increment(ref _badSignature);
        }

        public void CheckStop(IOException error)
        {
            Check(_siblingObserved.Task.IsCompletedSuccessfully && _headerCount == 1 &&
                _bodyAttempts == 0, "terminal response headers were missing, repeated or followed by an error body read");
            // An outer IOException may deliberately hide protocol details. If
            // a server error is exposed it must be the observed terminal one.
            for (Exception? current = error; current is not null; current = current.InnerException)
            {
                if (current is not EnvelopeHaServerException server) continue;
                Check(server.StatusCode == TerminalStatus, "the wrong transport failure won");
                if (TerminalStatus == HttpStatusCode.TooManyRequests && _mode != "stale-limit")
                    Check(server.RetryAfter is { } delay && delay > TimeSpan.FromSeconds(2), "lost Retry-After");
                if (_mode == "invalid-leader") Check(server.Code == "NOT_LEADER", "lost leader rejection");
            }
            _checkedStop = true;
        }

        public RosterHttpProbe(string mode, string actor, EnvelopeClientEngine sender,
            EnvelopeClientEngine primary, EnvelopeNativeClient native, Relay relay, WindowsClientState initial)
        {
            _mode = mode;
            _rebind = mode == "recover-leader";
            _sender = sender.State.Identity!.KeyId;
            _owner = sender.State.MultiDeviceAccount!.AccountKeyId;
            _actor = actor;
            _relay = relay;
            var previous = Element(sender.State.MultiDeviceAccount.OwnRosterJson);
            _version = previous.GetProperty("roster_version").GetUInt64();
            Require(initial.MultiDeviceAccount is { RosterPublished: true, RosterPublicationOperationId: null } account &&
                account.RosterVersions.GetValueOrDefault(_owner) == _version &&
                account.PeerRosters.ContainsKey(_owner), "HTTP case must start with an authenticated peer roster");
            if (_mode is not ("advance" or "revoked" or "stale-limit" or "stale-upgrade")) return;
            var remove = _mode == "revoked";
            var devices = previous.GetProperty("devices").EnumerateArray()
                .Where(device => !remove || device.GetProperty("device_id").GetString() != sender.State.DeviceId).ToArray();
            var revoked = previous.GetProperty("revoked_device_ids").EnumerateArray().Select(id => id.GetString()!).ToList();
            if (remove) revoked.Add(sender.State.DeviceId);
            var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            _changed = native.MultiDevice(JsonSerializer.Serialize(new
            {
                op = "create_roster", root_identity_json = primary.State.MultiDeviceAccount!.RootIdentityJson,
                roster_version = _version + 1, devices, revoked_device_ids = revoked,
                now_unix_ms = now, roster_expires_at_unix_ms = now + 365L * 24 * 60 * 60 * 1000,
            })).GetProperty("roster").Clone();
        }

        private void Check(bool ok, string message)
        {
            if (ok) return;
            var error = $"HTTP roster {_mode}: {message}";
            Interlocked.CompareExchange(ref _failure, error, null);
            throw new InvalidOperationException(error);
        }

        public void Verified(JsonElement roster)
        {
            if (roster.GetProperty("root_contact").GetProperty("key_id").GetString() != _owner) return;
            lock (_gate)
            {
                if (_mode == "advance")
                    Check(roster.GetProperty("roster_version").GetUInt64() == _version + 1,
                        "second stale speculative response must not be accepted");
                _verified++;
            }
        }

        public HaClusterStatus Status(HaClusterConfig config, Uri uri, long now)
        {
            lock (_gate)
            {
                if (_rebind) _afterFailureStatus++;
                var node = config.BusinessNodes.Single(n => new Uri(n.PublicUrl).Host == uri.Host);
                var leader = _rebind ? "S2" : "S1";
                return new(2, config.ClusterId, "1", "1", node.NodeId, node.NodeIncarnation,
                    Uri.UnescapeDataString(uri.Query[7..]), node.NodeId == leader ? "leader" : "follower",
                    "normal", leader, _rebind ? "2" : "1", "1", "1", true, "OK",
                    now.ToString(), (now + 60000).ToString(), ["account-devices","ha-v2"], "offline");
            }
        }

        public void BeforeBusinessWrite(int size)
        {
            lock (_gate)
                Check(_verified == size && _active == 0, "batch tried to commit before all fresh verifications");
        }

        public async Task<HttpResponseMessage> RespondAsync(HttpRequestMessage request, CancellationToken token,
            CancellationTokenSource cancel, TaskCompletionSource blocked, TaskCompletionSource release, bool busy)
        {
            HttpResponseMessage Ok(object body) => new(HttpStatusCode.OK) { Content = new StringContent(EnvelopeHaProtocol.Serialize(body)) };
            if (_mode == "recover-leader")
                Check(_afterFailureStatus > 0 && request.RequestUri!.Host == "standby.test",
                    "next sync reused the obsolete leader before discovery");
            var signed = Element(await request.Content!.ReadAsStringAsync(token));
            var auth = signed.GetProperty("auth");
            var encoded = signed.GetProperty("body_b64").GetString()!.Replace('-', '+').Replace('_', '/');
            using var parsed = JsonDocument.Parse(Convert.FromBase64String(encoded.PadRight((encoded.Length + 3) / 4 * 4, '=')));
            var body = parsed.RootElement;
            if (body.TryGetProperty("owner_key_id", out var owner))
                return Ok(await _relay.Lookup(owner.GetString()!, false, token));
            int call;
            lock (_gate)
            {
                Check(request.Method == HttpMethod.Post && body.GetProperty("device_key_id").GetString() == _sender &&
                    auth.GetProperty("actor_id").GetString() == _actor &&
                    auth.GetProperty("request_kind").GetString() == "lookup_device_roster" &&
                    !string.IsNullOrEmpty(auth.GetProperty("signature").GetString()) &&
                    !signed.TryGetProperty("identity_json", out _) &&
                    _nonces.Add(auth.GetProperty("nonce").GetString()!), "unsigned, reused, or misdirected lookup");
                var operation = auth.GetProperty("operation_id").GetString()!;
                call = _operations.Count + 1;
                if (StopsSync) Check(call <= (_mode.StartsWith("last-", StringComparison.Ordinal) ? 5 : 2),
                    "terminal error caused extra lookup or single-item fallback");
                if (_mode == "switch")
                    Check(request.RequestUri!.Host == (call < 3 ? "relay.test" : "standby.test"),
                        "retries and subsequent reads must use the new leader");
                var retry = call == 3 && (_mode is "retry" or "switch" or "first-retry");
                Check(!string.IsNullOrEmpty(operation) &&
                    (retry ? operation == _operations[_mode == "first-retry" ? 0 : 1] : !_operations.Contains(operation)),
                    "operation ID changed on retry or leaked across envelopes");
                _operations.Add(operation);
                _active++;
                _peak = Math.Max(_active, _peak);
                Check(_active <= 2, "more than two in-flight lookups");
                if (_mode == "short") Check(_active == 1 && _verified == call - 1, "short group must remain serial");
                else if (call <= 2) Check(_verified == 0, "the first pair did not overlap");
                else if (_mode is "retry" or "switch" or "advance" or "first-retry")
                    Check(_active == 1 && _verified == call - (_mode == "first-retry" ? 3 : 2), "failure or new watermark must disable speculation");
                else if (_mode != "busy")
                {
                    if (call <= 4) Check(_verified == 2, "the second pair crossed the first verification boundary");
                    else Check(_active == 1 && _verified == call - 1, "final lookup preceded four verified responses");
                }
            }
            try
            {
                // A serial implementation cannot satisfy these rendezvous.
                // Timeouts are guards against hangs, not latency assertions.
                if (_mode != "short" && (call <= 2 ||
                    call <= 4 && _mode is not ("retry" or "switch" or "advance" or "busy" or "first-retry")))
                {
                    var peer = _peers[(call - 1) / 2];
                    if (call % 2 == 1)
                    {
                        try { await peer.Task.WaitAsync(TimeSpan.FromSeconds(4), token); }
                        catch (TimeoutException) { Check(false, "speculative sibling never started"); throw; }
                    }
                    else
                    {
                        if (_mode == "cancel" && call == 4) cancel.Cancel();
                        peer.TrySetResult();
                    }
                    token.ThrowIfCancellationRequested();
                    if (_mode == "yield" && call >= 3)
                    {
                        if (call == 4) blocked.TrySetResult();
                        await release.Task.WaitAsync(TimeSpan.FromSeconds(5), token);
                    }
                }
                if (call == 1 && BlockFirst)
                {
                    await _siblingObserved.Task.WaitAsync(TimeSpan.FromSeconds(4), token);
                    if (InvalidFirst)
                    {
                        // Modify a valid roster while retaining the original signature.
                        // The ordinary native verifier must reject the first response.
                        var original = await _relay.Lookup(_sender, true, token);
                        var invalid = System.Text.Json.Nodes.JsonNode.Parse(original.GetProperty("roster").GetRawText())!;
                        invalid["roster_version"] = _version + 1;
                        return Ok(new { roster = invalid, object_version = (_version + 1).ToString() });
                    }
                }
                if (_mode == "dual-failure")
                {
                    if (call == 2)
                        return new(HttpStatusCode.ServiceUnavailable) { Content = new StringContent("{\"code\":\"BUSY\"}") };
                    var first = new HttpResponseMessage(HttpStatusCode.TooManyRequests)
                    {
                        Content = new StalledRosterContent(() => Interlocked.Increment(ref _bodyAttempts)),
                    };
                    first.Headers.RetryAfter = new(TimeSpan.FromSeconds(2));
                    return first;
                }
                if (StopsSync && _mode != "invalid-leader" &&
                    call == (BlockFirst ? 2 : _mode.StartsWith("last-", StringComparison.Ordinal) ? 5 : 1))
                {
                    var terminal = new HttpResponseMessage(TerminalStatus)
                    {
                        Content = new StalledRosterContent(() => Interlocked.Increment(ref _bodyAttempts)),
                    };
                    if (TerminalStatus == HttpStatusCode.TooManyRequests)
                        terminal.Headers.RetryAfter = new(_mode == "stale-limit"
                            ? TimeSpan.FromMilliseconds(10) : TimeSpan.FromSeconds(30));
                    return terminal;
                }
                if (_mode == "busy" && busy && call >= 2)
                    return new(HttpStatusCode.ServiceUnavailable) { Content = new StringContent("{\"code\":\"BUSY\"}") };
                if (_mode == "first-retry" && call == 2)
                {
                    await Task.Delay(TimeSpan.FromSeconds(4), token);
                    Check(false, "failed first lookup must drain its sibling before retry");
                }
                if ((_mode == "retry" && call == 2) || (_mode == "first-retry" && call == 1))
                {
                    var limited = new HttpResponseMessage(HttpStatusCode.TooManyRequests) { Content = new StringContent("{}") };
                    limited.Headers.RetryAfter = new(TimeSpan.FromMilliseconds(10));
                    return limited;
                }
                if ((_mode is "switch" or "invalid-leader") && call == 2)
                {
                    lock (_gate) _rebind = true;
                    return new(HttpStatusCode.ServiceUnavailable) { Content = new StringContent("{\"code\":\"NOT_LEADER\"}") };
                }
                if ((_mode == "revoked" && call >= 5) || (_mode is "advance" or "stale-limit" or "stale-upgrade" && call != 2))
                    return Ok(new { roster = _changed, object_version = (_version + 1).ToString() });
                return Ok(await _relay.Lookup(_sender, true, token));
            }
            finally { lock (_gate) _active--; }
        }

        public void CheckFinished(WindowsClientState disk)
        {
            lock (_gate)
            {
                var n = _operations.Count;
                Check(_failure is null, _failure ?? "probe failure");
                Check(_active == 0 && _peak == (_mode == "short" ? 1 : 2), "wrong concurrency or undrained transfer");
                if (StopsSync) Check(_checkedStop && _bodyAttempts == 0, "missing terminal failure");
                if (InvalidFirst)
                    Check(n == 2 && _verified == 0 && _badSignature == 1 && _afterFailureStatus == 0 &&
                        disk.MultiDeviceAccount!.RosterVersions[_owner] == _version,
                        "the failed sibling must take precedence over the invalid first signature without advancing authority");
                else if (_mode is "first-limit" or "first-upgrade" or "dual-failure")
                    Check(n == 2 && _verified == 0, "first lookup failure must discard its sibling");
                else if (_mode is "last-limit" or "last-upgrade")
                    Check(n == 5 && _verified == 4, "final lookup failure must discard the preceding checks");
                else if (_mode is "stale-limit" or "stale-upgrade")
                    Check(n == 2 && _verified == 1 && disk.MultiDeviceAccount!.RosterVersions[_owner] == _version + 1,
                        "discarded failure must stop this batch after the valid roster update");
                else if (_mode is "yield" or "cancel")
                    Check(n == 4, "a fifth lookup escaped interruption");
                else if (_mode == "busy")
                    Check(n >= 7 && _verified == 1, "failed speculative read must lead to individual deferrals");
                else if (_mode == "revoked")
                    Check(n >= 10 && _verified == n, "revocation did not force individual checks");
                else
                {
                    int expected = _mode == "short" ? 4 : 5;
                    int extra = _mode == "first-retry" ? 2 : _mode is "retry" or "switch" or "advance" ? 1 : 0;
                    Check(n == expected + extra && _verified == expected, $"expected {expected} verified and {extra} unused, got {_verified} verified in {n}");
                }
                if (_mode is "advance" or "revoked")
                    Check(disk.MultiDeviceAccount!.RosterVersions[_owner] == _version + 1,
                        "the signed directory advancement must be durable");
                if (_mode is "switch" or "recover-leader")
                    Check(_afterFailureStatus > 0 && disk.HaClusterWatermarks.Any(w => w.LeaderTerm == "2" &&
                        w.ActiveBaseUri == "https://standby.test/"), "new leader was not discovered and persisted");
            }
        }
    }
}

