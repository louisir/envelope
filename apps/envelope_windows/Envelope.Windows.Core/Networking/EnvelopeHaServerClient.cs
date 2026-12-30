using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Native;

namespace Envelope.Windows.Core.Networking;

public enum HaConnectionState { Discovering, ReadyNormal, ReadyDegraded, Suspect, NoQuorum, Recovering, UpgradeRequired }
public sealed record HaDeploymentTrust(string AdminPublic, IReadOnlyList<string> BootstrapUrls, string? ClusterId = null)
{
    public static HaDeploymentTrust? LoadBundled(string? directory = null)
    {
        var path = Path.Combine(directory ?? AppContext.BaseDirectory, "envelope-ha.json");
        return File.Exists(path) ? EnvelopeHaProtocol.Deserialize<HaDeploymentTrust>(File.ReadAllText(path)) : null;
    }
}

public sealed class EnvelopeHaServerException(string code, HttpStatusCode status, TimeSpan? retryAfter = null, string? reason = null)
    : IOException(code == "ACCOUNT_DEVICES_UNAVAILABLE"
        ? "当前中继尚未支持多设备账户，请等待中继升级后重试。"
        : $"HA 服务返回 {code} ({(int)status})。")
{
    public string Code { get; } = code;
    public HttpStatusCode StatusCode { get; } = status;
    public TimeSpan? RetryAfter { get; } = retryAfter;
    public string? Reason { get; } = reason;
    public bool CanRediscover => Code is "NOT_LEADER" or "NOT_READY" or "NO_QUORUM" or "REPLICA_UNAVAILABLE" or "PAYLOAD_UNAVAILABLE" ||
        (Code == "HTTP_ERROR" && RetryAfter is null &&
            StatusCode is HttpStatusCode.BadGateway or HttpStatusCode.ServiceUnavailable or HttpStatusCode.GatewayTimeout);
}

/// <summary>One shared discovery task, signed-config endpoint allowlist, fresh
/// nonce-bound leader status and durable anti-rollback watermarks. No HTTP redirect.</summary>
public sealed class EnvelopeHaServerClient : IDisposable
{
    private readonly IEnvelopeNativeClient _native;
    private readonly EnvelopeHaProtocol _protocol;
    private readonly HaDeploymentTrust _trust;
    private readonly HttpClient _http;
    private readonly bool _ownsHttp;
    private readonly Func<string, HaClusterWatermark, CancellationToken, Task> _persist;
    private readonly object _discoveryGate = new();
    private readonly CancellationTokenSource _lifetime = new();
    private Task<HaClusterStatus>? _discovery;
    private string? _configJson;
    private string? _persistedConfigJson;
    private HaClusterConfig? _config;
    private HaClusterWatermark? _watermark;
    private HaClusterStatus? _status;
    // A retired origin may still serve an unexpired, previously signed list.
    // Rotate only discovery GETs when that list produced no usable leader.
    private Uri? _nextDiscoveryOrigin;
    private long _readyAt;
    public HaConnectionState State { get; private set; } = HaConnectionState.Discovering;
    public Uri? ActiveBaseUri { get; private set; }
    public string? ConfigJson => _configJson;
    internal Action<string, int, int>? TimingForVerification { get; init; }
    private int _traceSequence;

    public EnvelopeHaServerClient(IEnvelopeNativeClient native, HaDeploymentTrust trust,
        string? cachedConfig, HaClusterWatermark? watermark,
        Func<string, HaClusterWatermark, CancellationToken, Task> persist, HttpClient? http = null)
    {
        _native = native; _protocol = new(native); _trust = trust; _persist = persist;
        if (string.IsNullOrWhiteSpace(trust.AdminPublic) || trust.BootstrapUrls.Count == 0)
            throw new InvalidDataException("HA 部署缺少固定管理员公钥或入口。");
        foreach (var url in trust.BootstrapUrls) _ = Endpoint(url);
        _http = http ?? new HttpClient(new SocketsHttpHandler { AllowAutoRedirect = false, ConnectTimeout = TimeSpan.FromSeconds(3) })
            { Timeout = Timeout.InfiniteTimeSpan };
        _ownsHttp = http is null;
        _configJson = cachedConfig;
        _persistedConfigJson = cachedConfig;
        _watermark = watermark;
    }

    public async Task<HaClusterStatus> DiscoverAsync(bool force = false, CancellationToken cancellationToken = default)
    {
        Task<HaClusterStatus> shared;
        lock (_discoveryGate)
        {
            var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            if (!force && State != HaConnectionState.UpgradeRequired && _status is not null &&
                _config is not null && HaSequence.Parse(_config.NotAfter) > now && HaSequence.Parse(_status.ExpiresAt) > now)
                return _status;
            if (_discovery is null || _discovery.IsCompleted)
                _discovery = DiscoverCoreAsync(_lifetime.Token);
            shared = _discovery;
        }
        // One caller cancellation cannot cancel another caller's leader lookup.
        return await shared.WaitAsync(cancellationToken).ConfigureAwait(false);
    }

    private async Task<HaClusterStatus> DiscoverCoreAsync(CancellationToken cancellationToken)
    {
        TraceDiscovery("discover_initial");
        try { return await DiscoverOnceAsync(cancellationToken, initial: true).ConfigureAwait(false); }
        catch (LeaderNotReadyException error)
        {
            var started = Stopwatch.GetTimestamp();
            if (error.Lag is { } lag && await ProbeLaggingLeaderAsync(lag, cancellationToken).ConfigureAwait(false) is { } ready)
                return ready;
            var remaining = TimeSpan.FromMilliseconds(500) - Stopwatch.GetElapsedTime(started);
            if (remaining > TimeSpan.Zero) await Task.Delay(remaining, cancellationToken).ConfigureAwait(false);
            TraceDiscovery("discover_retry");
            return await DiscoverOnceAsync(cancellationToken).ConfigureAwait(false);
        }
    }

    private void TraceDiscovery(string stage) => TimingForVerification?.Invoke(stage, 0, 0);

    // The coordinator reports OK for a valid leader lease even when a
    // just-committed entry has not reached the leader's local store yet.
    // One challenge to that node is allowed only on the transition from
    // recently ready to one entry behind. A failed sweep clears _status, so
    // repeated discovery while unavailable cannot keep taking this shortcut.
    private sealed record LagHint(HaBusinessNode Node, HaClusterStatus Status, HaClusterStatus[] Peers,
        HaClusterStatus Prior, long ReadyAt, string ConfigExpiry)
    {
        public bool IsFresh()
        {
            var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            return Stopwatch.GetElapsedTime(ReadyAt) <= TimeSpan.FromSeconds(10) &&
                HaSequence.Parse(Prior.ExpiresAt) + 5000 > now && HaSequence.Parse(ConfigExpiry) > now &&
                HaSequence.Parse(Status.ExpiresAt) > now && Peers.All(peer => HaSequence.Parse(peer.ExpiresAt) > now);
        }
    }

    private LagHint? JustBehind(HaClusterStatus prior, List<(HaBusinessNode Node, HaClusterStatus Status)> observations)
    {
        if (_config is null || _config.BusinessNodes.Count < 2 || observations.Count != _config.BusinessNodes.Count ||
            prior is not { Ready: true, Mode: "normal", Role: "leader", ReasonCode: "OK" } ||
            prior.NodeId != prior.LeaderNodeId || HaSequence.Parse(prior.LeaderTerm).IsZero) return null;
        var (node, leader) = observations[0];
        var peers = observations.Skip(1).Select(item => item.Status).ToArray();
        if (Endpoint(node.PublicUrl) != ActiveBaseUri || leader.NodeId != prior.NodeId || leader.Role != "leader" ||
            peers.Any(peer => peer.NodeId == leader.NodeId || peer.Role is not ("follower" or "recovering")) ||
            observations.Any(item => item.Status is not { Ready: false, Mode: "unavailable", ReasonCode: "OK" } ||
                item.Status.LeaderTerm != prior.LeaderTerm || item.Status.LeaderNodeId != prior.NodeId)) return null;
        var applied = HaSequence.Parse(leader.AppliedIndex);
        if (applied < HaSequence.Parse(prior.CommitIndex) || HaSequence.Parse(leader.CommitIndex) != applied + 1) return null;
        var hint = new LagHint(node, leader, peers, prior, _readyAt, _config.NotAfter);
        return hint.IsFresh() ? hint : null;
    }

    private async Task<HaClusterStatus?> ProbeLaggingLeaderAsync(LagHint hint, CancellationToken token)
    {
        var started = Stopwatch.GetTimestamp();
        var limit = TimeSpan.FromMilliseconds(70);
        using var budget = CancellationTokenSource.CreateLinkedTokenSource(token);
        budget.CancelAfter(limit);
        try
        {
            await Task.Delay(40, budget.Token).ConfigureAwait(false);
            if (Stopwatch.GetElapsedTime(started) >= limit || !hint.IsFresh())
            {
                TraceDiscovery("discover_early_skipped");
                return null;
            }
            TraceDiscovery("discover_early");
            var status = await ReadStatusAsync(hint.Node, token, probe: budget.Token).ConfigureAwait(false);
            token.ThrowIfCancellationRequested();
            if (!budget.IsCancellationRequested && Stopwatch.GetElapsedTime(started) < limit &&
                status.Ready && status.Role == "leader" && status.Mode == "normal" &&
                status.LeaderNodeId == hint.Node.NodeId && status.LeaderTerm == hint.Status.LeaderTerm && status.ReasonCode == "OK" &&
                HaSequence.Parse(status.AppliedIndex) >= HaSequence.Parse(hint.Status.CommitIndex))
            {
                TraceDiscovery("discover_early_ready");
                return Activate(hint.Node, status);
            }
            TraceDiscovery("discover_early_not_ready");
        }
        catch (OperationCanceledException) when (budget.IsCancellationRequested && !token.IsCancellationRequested)
        {
            TraceDiscovery("discover_early_timeout");
        }
        catch (EnvelopeHaServerException error) when (error.StatusCode == HttpStatusCode.TooManyRequests)
        {
            // No busy retry or 500 ms rediscovery over a Retry-After response.
            TraceDiscovery("discover_early_busy");
            State = HaConnectionState.Suspect;
            throw new IOException("服务器繁忙（HTTP 429），请稍后重试。", error);
        }
        catch (HttpRequestException)
        {
            TraceDiscovery("discover_early_transport");
        }
        catch (Exception error) when (error is not OperationCanceledException)
        {
            TraceDiscovery("discover_early_failed");
            if (State != HaConnectionState.UpgradeRequired) State = HaConnectionState.Suspect;
            throw new IOException("暂时无法验证主节点是否已就绪。", error);
        }
        return null;
    }

    private HaClusterStatus Activate(HaBusinessNode node, HaClusterStatus status)
    {
        _nextDiscoveryOrigin = null;
        ActiveBaseUri = Endpoint(node.PublicUrl);
        _readyAt = Stopwatch.GetTimestamp();
        _status = status;
        State = status.Mode == "normal" ? HaConnectionState.ReadyNormal : HaConnectionState.ReadyDegraded;
        return status;
    }

    private async Task<HaClusterStatus> ReadStatusAsync(HaBusinessNode node, CancellationToken token,
        Action? onBusy = null, CancellationToken? probe = null, Action? onHeaders = null)
    {
        var nonce = Encode(RandomNumberGenerator.GetBytes(32));
        var uri = Endpoint(node.PublicUrl);
        var path = $"v2/cluster/status?nonce={Uri.EscapeDataString(nonce)}";
        // The probe budget applies to read-only HTTP, never a watermark save.
        var json = probe is { } timeout
            ? await RequestOnceAtAsync(uri, path, null, timeout, statusProbe: true).ConfigureAwait(false)
            : await RequestAtAsync(uri, path, null, token, onBusy, onHeaders).ConfigureAwait(false);
        var config = _config!;
        // A small clock lead can exceed the verifier's one-second window.
        // Bound the wait and recheck the same signed reply against real time.
        HaClusterStatus Verify() => _protocol.VerifyStatus(_configJson!, json, nonce,
            DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(), StatusWatermark(config));
        HaClusterStatus status;
        try { status = Verify(); }
        catch (EnvelopeNativeException)
        {
            var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            var element = EnvelopeHaProtocol.Element(json);
            if (!element.TryGetProperty("issued_at", out var value) || value.ValueKind != JsonValueKind.String ||
                !long.TryParse(value.GetString(), out var issued) || issued <= now || issued > now + 3000) throw;
            await Task.Delay((int)Math.Max(25, issued - now - 950), probe ?? token).ConfigureAwait(false);
            status = Verify();
        }
        if (status.NodeId != node.NodeId) throw new InvalidDataException("状态响应节点与访问地址不一致。");
        var next = new HaClusterWatermark(status.ClusterId, status.ControlGeneration, status.ConfigEpoch,
            status.LeaderTerm, status.Role == "leader" && status.Ready ? uri.AbsoluteUri :
                _watermark?.ConfigEpoch == status.ConfigEpoch ? _watermark?.ActiveBaseUri : null);
        if (_watermark != next || _persistedConfigJson != _configJson)
        {
            await _persist(_configJson!, next, token).ConfigureAwait(false);
            _persistedConfigJson = _configJson;
        }
        _watermark = next;
        if (HaSequence.Parse(status.ExpiresAt) <= DateTimeOffset.UtcNow.ToUnixTimeMilliseconds())
            throw new InvalidDataException("状态保存完成时主节点证明已经过期，需重新探测。");
        return status;
    }

    internal sealed class DisconnectedException(string message, Exception cause) : IOException(message, cause);

    // The response-header boundary matters. Even a truncated body can be a
    // rate limit or an authorization error and must keep the usual backoff.
    private static bool LinkInterrupted(Exception error)
    {
        if (error is not HttpRequestException { StatusCode: null } http) return false;
        if (http.HttpRequestError == HttpRequestError.ResponseEnded) return true;
        if (http.HttpRequestError is not (HttpRequestError.ConnectionError or HttpRequestError.SecureConnectionError))
            return false;
        var cause = http.InnerException;
        // .NET 8 reports an EOF during the TLS handshake as a plain IOException.
        // Match only that specific diagnostic. Other versions/locales keep the
        // normal interval, including any nested certificate validation failure.
        if (http.HttpRequestError == HttpRequestError.SecureConnectionError &&
            cause?.GetType() == typeof(IOException) && cause.InnerException is null &&
            cause.Message == "Received an unexpected EOF or 0 bytes from the transport stream.") return true;
        if (cause is IOException { InnerException: SocketException socket }) cause = socket;
        return cause is SocketException { SocketErrorCode: SocketError.ConnectionReset or SocketError.ConnectionAborted
            or SocketError.ConnectionRefused or SocketError.NetworkDown or SocketError.NetworkUnreachable or SocketError.HostUnreachable }
            or EndOfStreamException;
    }

    private async Task<HaClusterStatus> DiscoverOnceAsync(CancellationToken cancellationToken, bool initial = false)
    {
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var prior = _status;
        var allowProbe = State == HaConnectionState.ReadyNormal && prior is not null;
        var disconnected = initial;
        void Busy() { allowProbe = false; TraceDiscovery("discover_busy"); }
        void Headers() => disconnected = false;
        State = HaConnectionState.Discovering;
        if (_configJson is not null)
        {
            try
            {
                var cached = _protocol.VerifyConfig(_configJson, _trust.AdminPublic, now);
                RejectConfigRollback(cached);
                _config = cached;
            }
            catch { _config = null; allowProbe = false; }
        }
        var candidates = (_config?.BusinessNodes.Select(node => node.PublicUrl) ?? [])
            .Concat(_trust.BootstrapUrls).Select(Endpoint).Distinct()
            .OrderByDescending(uri => uri == ActiveBaseUri).ToArray();
        var start = Array.FindIndex(candidates, url => url == _nextDiscoveryOrigin);
        if (start > 0) candidates = [.. candidates.Skip(start), .. candidates.Take(start)];
        // Accelerate only after trying every distinct endpoint in a verified
        // cached deployment. Never accelerate a cold or second sweep.
        disconnected &= _config is not null && _config.BusinessNodes.Count >= 2 &&
            _config.BusinessNodes.Select(node => Endpoint(node.PublicUrl)).Distinct().Count() == _config.BusinessNodes.Count;
        Exception? lastError = null;
        foreach (var url in candidates)
        {
            try
            {
                var json = await RequestAtAsync(url, "v2/cluster/config", null, cancellationToken, Busy, Headers).ConfigureAwait(false);
                var config = _protocol.VerifyConfig(json, _trust.AdminPublic, DateTimeOffset.UtcNow.ToUnixTimeMilliseconds());
                RejectConfigRollback(config);
                allowProbe &= json == _configJson;
                _nextDiscoveryOrigin = candidates[(Array.IndexOf(candidates, url) + 1) % candidates.Length];
                if (!config.BusinessNodes.Any(node => Endpoint(node.PublicUrl) == ActiveBaseUri))
                    ActiveBaseUri = null;
                _config = config; _configJson = json;
                break;
            }
            catch (Exception error) when (error is not OperationCanceledException || !cancellationToken.IsCancellationRequested)
            { disconnected &= LinkInterrupted(error); lastError = error; allowProbe = false; TraceDiscovery("discover_config_failed"); }
        }
        if (_config is null || _configJson is null) throw new IOException("没有可验证的 HA 集群配置。", lastError);
        RejectConfigRollback(_config);
        lastError = null;
        string? failedNode = null;
        var observations = new List<(HaBusinessNode Node, HaClusterStatus Status)>();
        foreach (var node in _config.BusinessNodes.OrderByDescending(node => ActiveBaseUri?.AbsoluteUri == Endpoint(node.PublicUrl).AbsoluteUri))
        {
            try
            {
                var status = await ReadStatusAsync(node, cancellationToken, Busy, onHeaders: Headers).ConfigureAwait(false);
                if (status.Role != "leader" || !status.Ready || status.Mode == "unavailable")
                {
                    var gap = HaSequence.Parse(status.CommitIndex) - HaSequence.Parse(status.AppliedIndex);
                    TraceDiscovery(status.ReasonCode == "NO_QUORUM" ? "discover_no_quorum" :
                        status.LeaderNodeId is null ? "discover_no_leader" :
                        status.ReasonCode != "OK" ? "discover_not_ready" :
                        status.Role == "recovering" ? "discover_recovering" :
                        status.Role == "follower" ? "discover_follower" :
                        gap == 1 ? "discover_leader_gap_one" : "discover_leader_unavailable");
                    observations.Add((node, status));
                    State = status.Role == "recovering" ? HaConnectionState.Recovering : HaConnectionState.NoQuorum;
                    continue;
                }
                TraceDiscovery(status.Mode == "normal" ? "discover_ready" : "discover_degraded");
                return Activate(node, status);
            }
            catch (Exception error) when (error is not OperationCanceledException || !cancellationToken.IsCancellationRequested)
            { disconnected &= LinkInterrupted(error); lastError = error; failedNode = node.NodeId; TraceDiscovery("discover_status_failed"); }
        }
        var lag = allowProbe && lastError is null && prior is not null ? JustBehind(prior, observations) : null;
        _status = null; ActiveBaseUri = null;
        if (lastError is not null)
        {
            // A transport, overload, verification or local persistence failure
            // is not evidence that the cluster has lost its quorum.
            State = HaConnectionState.Suspect;
            var reason = lastError switch
            {
                EnvelopeHaServerException { StatusCode: HttpStatusCode.TooManyRequests } => "服务器繁忙（HTTP 429），请稍后重试。",
                EnvelopeHaServerException serverError => serverError.Message,
                OperationCanceledException => "连接或响应超时，请稍后重试。",
                HttpRequestException => "网络连接失败，请检查网络后重试。",
                _ => lastError.Message,
            };
            var message = $"暂时无法确认可用主节点（{failedNode}）：{reason}";
            if (disconnected) throw new DisconnectedException(message, lastError);
            throw new IOException(message, lastError);
        }
        State = HaConnectionState.Recovering;
        var details = observations.Select(item => item.Status).Select(status =>
            $"{status.NodeId}: {status.Role}, ready={status.Ready}, 数据进度 {status.AppliedIndex}/{status.CommitIndex}, {status.ReasonCode}");
        throw new LeaderNotReadyException($"主节点暂未就绪，请稍后重试。{string.Join("；", details)}", lag);
    }

    // A verified membership change advances the epoch, not the leadership term.
    // Keep the term floor until a new control generation is authenticated.
    private HaClusterWatermark StatusWatermark(HaClusterConfig config) =>
        new(config.ClusterId, config.ControlGeneration, config.ConfigEpoch,
            _watermark is { } saved && saved.ControlGeneration == config.ControlGeneration ? saved.LeaderTerm : "0");

    private void RejectConfigRollback(HaClusterConfig config)
    {
        if (_trust.ClusterId is not null && config.ClusterId != _trust.ClusterId)
            throw new InvalidDataException("签名配置不属于发行包固定的集群。");
        foreach (var node in config.BusinessNodes) _ = Endpoint(node.PublicUrl);
        if (_config is { } known &&
            (known.ClusterId != config.ClusterId ||
             HaSequence.Parse(config.ControlGeneration) < HaSequence.Parse(known.ControlGeneration) ||
             HaSequence.Parse(config.ConfigEpoch) < HaSequence.Parse(known.ConfigEpoch) ||
             config.ConfigEpoch == known.ConfigEpoch && config.Signature != known.Signature))
            throw new InvalidDataException("拒绝配置回退或同版本成员冲突。");
        if (_watermark is not { } watermark) return;
        if (config.ClusterId != watermark.ClusterId || HaSequence.Parse(config.ControlGeneration) < HaSequence.Parse(watermark.ControlGeneration) ||
            HaSequence.Parse(config.ConfigEpoch) < HaSequence.Parse(watermark.ConfigEpoch) ||
            config.ControlGeneration != watermark.ControlGeneration && config.ConfigEpoch == watermark.ConfigEpoch)
            throw new InvalidDataException("拒绝集群配置回退或切换到不同集群。");
    }

    private string SignRequest(HaClusterConfig config, string kind, object body, string identityJson,
        string actorId, string operationId)
    {
        if (kind is RosterKind or "publish_device_roster" &&
            _status?.Capabilities?.Contains("account-devices", StringComparer.Ordinal) != true)
            throw new EnvelopeHaServerException("ACCOUNT_DEVICES_UNAVAILABLE", HttpStatusCode.NotImplemented);
        var bodyBytes = Encoding.UTF8.GetBytes(EnvelopeHaProtocol.Serialize(body));
        var auth = new
        {
            protocol_version = 2, cluster_id = config.ClusterId, control_generation = config.ControlGeneration,
            config_epoch = config.ConfigEpoch, actor_id = actorId, operation_id = operationId,
            nonce = Encode(RandomNumberGenerator.GetBytes(32)), requested_at = EnvelopeHaProtocol.Decimal(DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()),
            request_kind = kind, body_sha256 = Encode(SHA256.HashData(bodyBytes)), signature = "",
        };
        return _native.HaV2(EnvelopeHaProtocol.Serialize(new { op = "sign_request", identity_json = identityJson, auth, body_b64 = Encode(bodyBytes) })).GetRawText();
    }

    // One signed transfer belongs to one already receipt-checked inbox item.
    // No discovery, retry, shared state update or roster acceptance occurs on
    // the transfer path. The engine drains both attempts under its gate.
    internal sealed class InboxRosterRead(HaEnvelopeBinding binding, HaClusterStatus status,
        HaClusterConfig config, Uri endpoint, object body, string operationId, Task<string> response)
    {
        internal readonly HaEnvelopeBinding Binding = binding;
        internal readonly HaClusterStatus Status = status;
        internal readonly HaClusterConfig Config = config;
        internal readonly Uri Endpoint = endpoint;
        internal readonly object Body = body;
        internal readonly string OperationId = operationId;
        internal readonly Task<string> Response = response;
    }

    private const string RosterPath = "v2/accounts/devices/lookup";
    private const string RosterKind = "lookup_device_roster";
    private long _rosterRetryAt;

    // The engine serializes reply processing. A later sync must respect a
    // long Retry-After even when its response belonged to a discarded sibling.
    private void NoteRosterLimit(EnvelopeHaServerException error)
    {
        if (error.StatusCode is not (HttpStatusCode.TooManyRequests or HttpStatusCode.ServiceUnavailable) ||
            error.RetryAfter is not { } delay || delay <= TimeSpan.Zero) return;
        var until = Environment.TickCount64 + (long)Math.Ceiling(delay.TotalMilliseconds);
        _rosterRetryAt = Math.Max(_rosterRetryAt, until);
    }

    private bool CurrentRosterLeader(HaClusterStatus status, HaClusterConfig config, Uri endpoint)
    {
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        return State == HaConnectionState.ReadyNormal && ActiveBaseUri == endpoint &&
            ReferenceEquals(_config, config) && ReferenceEquals(_status, status) &&
            status is { Ready: true, Role: "leader", Mode: "normal" } && status.LeaderNodeId == status.NodeId &&
            HaSequence.Parse(config.NotAfter) > now && HaSequence.Parse(status.ExpiresAt) > now;
    }

    internal bool CurrentRosterLeader(InboxRosterRead read) =>
        CurrentRosterLeader(read.Status, read.Config, read.Endpoint);

    internal InboxRosterRead? TryStartInboxRoster(HaEnvelopeBinding binding, string identityJson, string actorId,
        CancellationToken token)
    {
        token.ThrowIfCancellationRequested();
        if (_status is not { } status || _config is not { } config || ActiveBaseUri is not { } endpoint ||
            !CurrentRosterLeader(status, config, endpoint) || binding.RecipientKeyId != actorId) return null;
        var body = new { device_key_id = binding.SenderKeyId };
        var operationId = Guid.NewGuid().ToString("N");
        var signed = SignRequest(config, RosterKind, body, identityJson, actorId, operationId);
        token.ThrowIfCancellationRequested();
        if (!CurrentRosterLeader(status, config, endpoint) ||
            HaSequence.Parse(binding.NotAfter) <= DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()) return null;
        return new(binding, status, config, endpoint, body, operationId,
            RequestOnceAtAsync(endpoint, RosterPath, signed, token, inboxRead: true));
    }

    // Even a discarded sibling can tell us that our leadership proof is
    // obsolete. A delayed reply must not invalidate a newer discovery.
    internal void ObserveInboxRoster(InboxRosterRead read)
    {
        if (read.Response.Exception?.InnerException is not EnvelopeHaServerException error) return;
        // Cancellation or a second failed lookup can preempt even a short wait.
        NoteRosterLimit(error);
        if (error.Code == "UPGRADE_REQUIRED")
            State = HaConnectionState.UpgradeRequired;
        if (error.CanRediscover && ReferenceEquals(_status, read.Status) && ReferenceEquals(_config, read.Config))
        {
            _status = null;
            if (State != HaConnectionState.UpgradeRequired) State = HaConnectionState.Suspect;
        }
    }

    internal Task<string> FinishInboxRosterAsync(InboxRosterRead read, string sender, string identityJson,
        string actorId, CancellationToken token)
    {
        token.ThrowIfCancellationRequested();
        if (read.Binding.RecipientKeyId != actorId || read.Binding.SenderKeyId != sender)
            throw new InvalidDataException("收件名单查询上下文发生变化。");
        return SendCoreAsync(RosterPath, RosterKind, read.Body, identityJson, actorId, read.OperationId,
            token, read.Response);
    }

    // Called under the engine gate. Only the HTTP transfer overlaps with
    // other transfers. Discovery, signing, retries and watermark writes stay
    // on the serial control path. Never start from stale leadership evidence.
    internal Task<string>? TryStartStore(object body, string identityJson, string actorId,
        string operationId, CancellationToken cancellationToken, out bool expired)
    {
        cancellationToken.ThrowIfCancellationRequested();
        expired = false;
        if (_config is not { } config || ActiveBaseUri is not { } endpoint || _status is not { } status ||
            State is not (HaConnectionState.ReadyNormal or HaConnectionState.ReadyDegraded)) return null;
        expired = HaSequence.Parse(status.ExpiresAt) <= DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        if (expired) return null;
        TimingForVerification?.Invoke("store_sign_start", 0, 0);
        var signed = SignRequest(config, "store_envelope", body, identityJson, actorId, operationId);
        TimingForVerification?.Invoke("store_signed", 0, 0);
        return RequestAtAsync(endpoint, "v2/envelopes", signed, cancellationToken);
    }

    internal Task<string> FinishStoreAsync(Task<string> first, object body, string identityJson, string actorId,
        string operationId, CancellationToken cancellationToken) =>
        SendCoreAsync("v2/envelopes", "store_envelope", body, identityJson, actorId, operationId, cancellationToken, first);

    public Task<string> SendAsync(string path, string kind, object body, string identityJson,
        string actorId, string operationId, CancellationToken cancellationToken = default) =>
        SendCoreAsync(path, kind, body, identityJson, actorId, operationId, cancellationToken, null);

    private async Task<string> SendCoreAsync(string path, string kind, object body, string identityJson,
        string actorId, string operationId, CancellationToken cancellationToken, Task<string>? first)
    {
        var rediscover = false;
        for (var attempt = 0; attempt < 2; attempt++)
        {
            Task<string> response;
            if (attempt == 0 && first is not null) response = first;
            else
            {
                await DiscoverAsync(force: rediscover, cancellationToken).ConfigureAwait(false);
                var request = SignRequest(_config!, kind, body, identityJson, actorId, operationId);
                response = RequestAtAsync(ActiveBaseUri!, path, request, cancellationToken);
            }
            try { return await response.ConfigureAwait(false); }
            catch (EnvelopeHaServerException error) when (error.CanRediscover && attempt == 0)
            {
                // A busy replica can require rediscovery and a minimum delay.
                // Keep long waits on the durable retry queue, as for 429.
                if (path == "v2/envelopes" && error.StatusCode == HttpStatusCode.ServiceUnavailable &&
                    error.Code == "REPLICA_UNAVAILABLE" && error.RetryAfter is { } delay && delay > TimeSpan.Zero)
                {
                    if (delay > TimeSpan.FromSeconds(2)) throw;
                    await Task.Delay(delay, cancellationToken).ConfigureAwait(false);
                }
                TimingForVerification?.Invoke("rediscover", 0, (int)error.StatusCode);
                _status = null;
                State = HaConnectionState.Suspect;
                rediscover = true;
            }
            catch (EnvelopeHaServerException error) when (attempt == 0 && CanRetryBusy(error))
            {
                // The operation ID and business body remain unchanged on retry.
                // Busy is not a leadership change; don't create a discovery storm.
                TimingForVerification?.Invoke("busy_wait", 0, (int)error.StatusCode);
                if (path == RosterPath) NoteRosterLimit(error);
                await Task.Delay(BusyDelay(error), cancellationToken).ConfigureAwait(false);
                if (path == RosterPath)
                {
                    // Timer completions can precede the monotonic deadline by a tick.
                    while (Environment.TickCount64 < _rosterRetryAt)
                        await Task.Delay(1, cancellationToken).ConfigureAwait(false);
                }
            }
            catch (EnvelopeHaServerException error) when (path == RosterPath && error.CanRediscover)
            {
                // A second rejection exhausts this lookup. The next legitimate
                // request must rediscover instead of using a cached rejected peer.
                _status = null;
                if (State != HaConnectionState.UpgradeRequired) State = HaConnectionState.Suspect;
                throw;
            }
            catch (EnvelopeHaServerException error) when (path == RosterPath &&
                error.StatusCode is HttpStatusCode.TooManyRequests or HttpStatusCode.ServiceUnavailable)
            {
                NoteRosterLimit(error);
                throw;
            }
            catch (HttpRequestException) when (attempt == 0)
            { _status = null; State = HaConnectionState.Suspect; rediscover = true; }
            catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested && attempt == 0)
            { _status = null; State = HaConnectionState.Suspect; rediscover = true; }
        }
        throw new IOException("HA 请求在重新发现后仍不可用。");
    }

    // A wait only shortens the next ordinary sync interval. Never use this
    // volatile hint as a mailbox cursor, proof of delivery, or leadership proof.
    private sealed record WatchKey(Uri Endpoint, string Actor, string Generation, string Epoch, string LeaderTerm);
    private (WatchKey Key, string Revision)? _lastWatch;
    private (WatchKey Key, long Until)? _watchCooldown;
    internal const int FallbackPollMs = 5000;
    private const int WaitMs = 4500;

    // Called by the single automation loop under the engine gate. Sign now and
    // capture the trusted endpoint. The network wait never runs discovery or a
    // watermark write concurrently with a user action after the gate is released.
    internal Task<int>? TryWatchMailboxAsync(string identityJson, string actorId, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        if (ActiveBaseUri is not { } endpoint ||
            _config is not { } config || _status is not { } status ||
            State is not (HaConnectionState.ReadyNormal or HaConnectionState.ReadyDegraded)) return null;
        var key = new WatchKey(endpoint, actorId, config.ControlGeneration, config.ConfigEpoch, status.LeaderTerm);
        // A delayed reply from a previous device or leader must not disable this watch.
        if (_watchCooldown is { } cooldown && cooldown.Key == key && Environment.TickCount64 < cooldown.Until)
            return null;
        if (HaSequence.Parse(status.ExpiresAt) <= DateTimeOffset.UtcNow.ToUnixTimeMilliseconds())
            return Task.FromResult(250); // A fresh normal sync will renew the proof.
        var revision = _lastWatch is { } last && last.Key == key ? last.Revision : "";
        var signed = SignRequest(config, "pull_mailbox", new { revision, wait_ms = WaitMs },
            identityJson, actorId, Guid.NewGuid().ToString("N"));
        return WatchMailboxAsync(key, revision, signed, cancellationToken);
    }

    // Return the remaining delay (milliseconds), including a floor to prevent
    // busy loops on an unsolicited or repeatedly changing hint.
    private async Task<int> WatchMailboxAsync(WatchKey key, string revision, string signed, CancellationToken cancellationToken)
    {
        var started = Environment.TickCount64;
        var interval = FallbackPollMs;
        try
        {
            var path = $"v2/mailbox/{Uri.EscapeDataString(key.Actor)}/wait";
            var json = await RequestOnceAtAsync(key.Endpoint, path, signed, cancellationToken, advisory: true).ConfigureAwait(false);
            var hint = EnvelopeHaProtocol.Element(json);
            if (hint.ValueKind == JsonValueKind.Object &&
                hint.TryGetProperty("protocol_version", out var version) && version.ValueKind == JsonValueKind.Number &&
                version.TryGetInt32(out var protocol) && protocol == 2 &&
                hint.TryGetProperty("revision", out var token) && token.ValueKind == JsonValueKind.String &&
                token.GetString() is { Length: 64 } next && next.All(char.IsAsciiHexDigit) &&
                hint.TryGetProperty("changed", out var changed) && changed.ValueKind is JsonValueKind.True or JsonValueKind.False &&
                changed.GetBoolean() == (revision != next))
            {
                _lastWatch = (key, next);
                TimingForVerification?.Invoke(changed.GetBoolean() ? "watch_changed" : "watch_idle", 0, 0);
                interval = changed.GetBoolean() ? 100 : WaitMs;
            }
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }
        catch (EnvelopeHaServerException error)
        {
            if (error.StatusCode is HttpStatusCode.Forbidden or HttpStatusCode.NotFound or HttpStatusCode.MethodNotAllowed)
                _watchCooldown = (key, Environment.TickCount64 + 300_000);
            else if (error.StatusCode == HttpStatusCode.TooManyRequests)
                _watchCooldown = (key, Environment.TickCount64 +
                    (long)Math.Max(FallbackPollMs, (error.RetryAfter ?? TimeSpan.FromSeconds(30)).TotalMilliseconds));
        }
        catch (Exception error) when (error is IOException or HttpRequestException or OperationCanceledException or JsonException or InvalidDataException)
        {
            // A lost or malformed hint cannot suppress the regular signed pull.
        }
        return (int)Math.Max(0, interval - (Environment.TickCount64 - started));
    }

    private async Task<string> RequestAtAsync(Uri uri, string path, string? body, CancellationToken cancellationToken, Action? onBusy = null, Action? onHeaders = null)
    {
        try { return await RequestOnceAtAsync(uri, path, body, cancellationToken, onHeaders: onHeaders).ConfigureAwait(false); }
        catch (EnvelopeHaServerException error) when (body is null && CanRetryBusy(error))
        {
            onBusy?.Invoke();
            // A bounded retry of read-only discovery uses a new server status
            // response; signature, nonce, expiry and watermark checks still apply.
            await Task.Delay(BusyDelay(error), cancellationToken).ConfigureAwait(false);
            return await RequestOnceAtAsync(uri, path, body, cancellationToken).ConfigureAwait(false);
        }
    }

    private static TimeSpan BusyDelay(EnvelopeHaServerException error) =>
        error.RetryAfter is { } delay && delay > TimeSpan.Zero ? delay : TimeSpan.FromSeconds(1);

    private static bool CanRetryBusy(EnvelopeHaServerException error) =>
        error.StatusCode == HttpStatusCode.TooManyRequests &&
        (error.RetryAfter is null || error.RetryAfter <= TimeSpan.FromSeconds(2));

    // Only a closed set of labels reaches the lab observer. Paths, URLs,
    // signed payloads, identifiers and error messages never leave this class.
    private sealed class RequestTiming(Action<string, int, int> trace, int sequence) : IDisposable
    {
        public void Mark(string name, int status = 0) => trace(name, sequence, status);
        public void Dispose() => Mark("http_end");
    }

    private static TimeSpan? RetryAfter(HttpResponseMessage response)
    {
        var header = response.Headers.RetryAfter;
        if (header?.Date is not { } date) return header?.Delta;
        var remaining = date - DateTimeOffset.UtcNow;
        return remaining > TimeSpan.Zero ? remaining : TimeSpan.Zero;
    }

    private async Task<string> RequestOnceAtAsync(Uri uri, string path, string? body, CancellationToken cancellationToken,
        bool advisory = false, bool statusProbe = false, Action? onHeaders = null, bool inboxRead = false)
    {
        if (path == RosterPath && _rosterRetryAt > Environment.TickCount64)
        {
            cancellationToken.ThrowIfCancellationRequested();
            throw new IOException("设备名单查询仍在限流等待时间内。");
        }
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken, _lifetime.Token);
        var largeTransfer = body?.Length > 256 * 1024 || path.EndsWith("/pull", StringComparison.Ordinal);
        timeout.CancelAfter(advisory ? FallbackPollMs : largeTransfer ? 60_000 : 8000);
        using var request = new HttpRequestMessage(body is null ? HttpMethod.Get : HttpMethod.Post, new Uri(uri, path));
        if (body is not null) request.Content = new StringContent(body, Encoding.UTF8, "application/json");
        using var timing = TimingForVerification is { } trace ? new RequestTiming(trace, Interlocked.Increment(ref _traceSequence)) : null;
        timing?.Mark(path switch
        {
            "v2/envelopes" => "http_store",
            "v2/accounts/devices/lookup" => "http_roster",
            "v2/cluster/config" => "http_config",
            _ when path.StartsWith("v2/cluster/status?", StringComparison.Ordinal) => "http_leader",
            _ when path.EndsWith("/wait", StringComparison.Ordinal) => "http_wait",
            _ when path.EndsWith("/pull", StringComparison.Ordinal) => "http_pull",
            _ when path.EndsWith("/results", StringComparison.Ordinal) => "http_results",
            _ when path.EndsWith("/status", StringComparison.Ordinal) => "http_delivery",
            _ => "http_other",
        });
        using var response = await _http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, timeout.Token).ConfigureAwait(false);
        onHeaders?.Invoke();
        timing?.Mark("http_headers", (int)response.StatusCode);
        if (inboxRead && response.RequestMessage?.RequestUri is { } actual && actual != new Uri(uri, path))
            throw new InvalidDataException("设备名单查询不能切换入口。");
        // A slow error body must not turn an observed rate limit into a
        // probe timeout followed by a second discovery before Retry-After.
        if ((statusProbe || path == RosterPath) && response.StatusCode == HttpStatusCode.TooManyRequests)
            throw new EnvelopeHaServerException("RATE_LIMITED", response.StatusCode, RetryAfter(response));
        // Explicit backoff overrides rediscovery, including for a slow or
        // non-JSON proxy response. Only this lookup is deferred.
        if (path == RosterPath && response.StatusCode == HttpStatusCode.ServiceUnavailable &&
            RetryAfter(response) is { } defer && defer > TimeSpan.Zero)
            throw new EnvelopeHaServerException("HTTP_ERROR", response.StatusCode, defer);
        if (path == RosterPath && response.StatusCode == HttpStatusCode.UpgradeRequired)
        {
            if (!inboxRead) State = HaConnectionState.UpgradeRequired;
            throw new EnvelopeHaServerException("UPGRADE_REQUIRED", response.StatusCode);
        }
        var sizeLimit = advisory ? 4096 : 16 * 1024 * 1024;
        if (response.Content.Headers.ContentLength > sizeLimit) throw new InvalidDataException("HA 响应超过容量上限。");
        await using var stream = await response.Content.ReadAsStreamAsync(timeout.Token).ConfigureAwait(false);
        using var data = new MemoryStream();
        var buffer = new byte[Math.Min(sizeLimit, 65536)];
        int read;
        while ((read = await stream.ReadAsync(buffer, timeout.Token).ConfigureAwait(false)) > 0)
        {
            if (data.Length + read > sizeLimit) throw new InvalidDataException("HA 响应超过容量上限。");
            data.Write(buffer, 0, read);
        }
        timing?.Mark("http_body");
        var json = Encoding.UTF8.GetString(data.ToArray());
        if (!response.IsSuccessStatusCode)
        {
            var code = response.StatusCode switch
            {
                HttpStatusCode.UpgradeRequired => "UPGRADE_REQUIRED",
                HttpStatusCode.TooManyRequests => "RATE_LIMITED",
                _ => "HTTP_ERROR",
            };
            string? reason = null;
            try
            {
                var error = EnvelopeHaProtocol.Element(json);
                if (error.TryGetProperty("code", out var value)) code = value.GetString() ?? code;
                if (error.TryGetProperty("reason", out var detail)) reason = detail.GetString();
            }
            catch (JsonException) { }
            if (!advisory && !inboxRead && code == "UPGRADE_REQUIRED") State = HaConnectionState.UpgradeRequired;
            throw new EnvelopeHaServerException(code, response.StatusCode, RetryAfter(response), reason);
        }
        _ = EnvelopeHaProtocol.Element(json);
        return json;
    }

    private static Uri Endpoint(string url)
    {
        if (!Uri.TryCreate(url.EndsWith('/') ? url : url + "/", UriKind.Absolute, out var uri) ||
            uri.Scheme != Uri.UriSchemeHttps || !string.IsNullOrEmpty(uri.UserInfo) || !string.IsNullOrEmpty(uri.Query) || !string.IsNullOrEmpty(uri.Fragment))
            throw new InvalidDataException("HA 入口必须使用无用户信息、query 或 fragment 的 HTTPS URL。");
        return uri;
    }
    private sealed class LeaderNotReadyException(string message, LagHint? lag) : IOException(message)
    {
        public LagHint? Lag { get; } = lag;
    }
    private static string Encode(byte[] bytes) => Convert.ToBase64String(bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_');
    public void Dispose() { _lifetime.Cancel(); _lifetime.Dispose(); if (_ownsHttp) _http.Dispose(); }
}
