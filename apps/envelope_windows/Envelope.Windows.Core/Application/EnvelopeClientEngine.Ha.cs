using System.Globalization;
using System.Security.Cryptography;
using System.Text.Json;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Networking;

namespace Envelope.Windows.Core.Application;

// Only raised before automatic multi-device sync starts any business request.
public sealed class AutomaticSyncDisconnectedException : IOException
{
    internal AutomaticSyncDisconnectedException(Exception cause) : base(cause.Message, cause) { }
    public long PendingRetryAfter { get; } = Environment.TickCount64 + EnvelopeHaServerClient.FallbackPollMs;
    internal int DelayMs { get; } = Random.Shared.Next(1500, 2001);
    public Task WaitAsync(CancellationToken token) => Task.Delay(DelayMs, token);
}

public sealed partial class EnvelopeClientEngine
{
    private long _haRegisteredRouteRenewAfterUnixMs;
    private string? _haRegisteredRouteTicket;
    private const int ResultBatchSize = 20;
    private const int MaxAutomaticResults = 5 * ResultBatchSize;
    private const int AutomaticResultBudgetMs = 2000;

    // A full successful pass may leave a long queue of durable, unsent
    // receipts. Allow at most one short follow-up without downloading the
    // same bodies again. The next pass must pull, even under continuous load.
    private (string Actor, long CompletedAt)? _receiptContinuation;

    internal static bool CanContinueResults((string Actor, long CompletedAt)? previous,
        long now, string actor, bool automatic, bool atEnd, IEnumerable<HaRecipientResultDescriptor> outbox) =>
        automatic && atEnd && previous is { } last && last.Actor == actor &&
        now - last.CompletedAt is >= 0 and < AutomaticResultBudgetMs &&
        outbox.Any(item => item.RecipientKeyId == actor && !item.Replicated && item.LastSentAtUnixMs is null);

    public async Task WaitForNextAutomaticSyncAsync(MailboxSyncResult? lastSync, CancellationToken cancellationToken)
    {
        if (lastSync?.YieldedForSend == true)
        {
            cancellationToken.ThrowIfCancellationRequested();
            return;
        }
        // Only the signing step needs client state. Holding _gate for the
        // network wait would block a user's Send or Sync Now for up to 5 s.
        Task<int>? wait = null;
        if (lastSync is not null && UsesHaRelay)
            wait = await ReadStateAsync(state =>
            {
                if (!state.Settings.AutoSyncEnabled || state.MultiDeviceAccount is null || state.Identity is not { } identity)
                    return null;
                // A recovering client may have many more results than fit into
                // a single upload batch. Do not wait for unrelated new mail.
                if (HasMoreHaResults(lastSync, state.RecipientResultOutbox, identity.KeyId))
                    return Task.FromResult(200);
                return _haServer?.TryWatchMailboxAsync(identity.IdentityJson, identity.KeyId, cancellationToken);
            }, cancellationToken).ConfigureAwait(false);
        var delayMs = wait is not null ? await wait.ConfigureAwait(false) :
            UsesHaRelay ? EnvelopeHaServerClient.FallbackPollMs : 30_000;
        await Task.Delay(delayMs, cancellationToken).ConfigureAwait(false);
    }

    internal static bool HasMoreHaResults(MailboxSyncResult lastSync, IEnumerable<HaRecipientResultDescriptor> outbox, string actorId) =>
        lastSync.Acknowledged >= ResultBatchSize &&
        outbox.Any(item => item.RecipientKeyId == actorId && !item.Replicated && item.LastSentAtUnixMs is null);

    internal static bool AlreadyAppliedToAccount(MultiDeviceAccountState account, IEnumerable<HaRecipientResultDescriptor> outbox,
        HaEnvelopeBinding binding, long notAfter) =>
        outbox.Any(item => item.BusinessApplied && item.Outcome == HaDeliveryState.Delivered &&
            item.SenderKeyId == binding.SenderKeyId && item.RecipientKeyId == binding.RecipientKeyId &&
            item.EnvelopeId == binding.EnvelopeId && item.EnvelopeSha256 == binding.EnvelopeSha256 &&
            item.ReceivedAtUnixMs < notAfter && item.LogicalMessageId is { } id && account.AppliedEvents.ContainsKey(id));

    private async Task<string> SendHaAuthorizedCoreAsync(string path, string kind, object body, string identityJson,
        string actorId, string operationId, CancellationToken cancellationToken)
    {
        var server = RequireHaServerCore();
        try { return await server.SendAsync(path, kind, body, identityJson, actorId, operationId, cancellationToken).ConfigureAwait(false); }
        catch (EnvelopeHaServerException error) when (!HasMultiDeviceAccount && error.Code == "AUTH_FAILED" && error.Reason == "NOT_REGISTERED")
        {
            _haRegisteredRouteRenewAfterUnixMs = 0;
            await RegisterHaRouteCoreAsync(cancellationToken).ConfigureAwait(false);
            return await server.SendAsync(path, kind, body, identityJson, actorId, operationId, cancellationToken).ConfigureAwait(false);
        }
    }

    private async Task<bool> ApplyP2pResultsCoreAsync(EnvelopeP2pAck ack, string contactJson, CancellationToken cancellationToken)
    {
        // Every result is verified against its own sealed envelope and saved independently.
        // Only a durable terminal result for this ACK's exact ID can end transport fallback.
        var confirmed = false;
        try
        {
            foreach (var json in ack.RecipientResultsJson ?? [])
            {
                var result = EnvelopeHaProtocol.Deserialize<HaRecipientResult>(json);
                var terminal = await ApplyRecipientResultCoreAsync(result.EnvelopeId, json, contactJson, cancellationToken)
                    .ConfigureAwait(false);
                if (terminal && result.EnvelopeId == ack.EnvelopeId) confirmed = true;
            }
            if (ack.RecipientResultJson is { } primary)
                confirmed |= await ApplyRecipientResultCoreAsync(ack.EnvelopeId, primary, contactJson, cancellationToken)
                    .ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }
        catch (Exception error) when (confirmed)
        {
            // A later invalid result or failed save cannot undo proof already committed above.
            await LogAsync("warn", "p2p_additional_result_failed", new Dictionary<string, object?>
            {
                ["envelope_id"] = ack.EnvelopeId,
                ["error"] = error.GetType().Name,
            }, cancellationToken).ConfigureAwait(false);
        }
        return confirmed;
    }

    private async Task<DeliveryResult?> TryDeliverHaRouteCoreAsync(Models.StoredContact contact, string envelopeId,
        string envelopeBase64, CancellationToken cancellationToken)
    {
        if (string.IsNullOrWhiteSpace(contact.DeviceId)) return null;
        string? ticket = null;
        try
        {
            var identity = RequireIdentity();
            var response = await SendHaAuthorizedCoreAsync($"v2/routes/{Uri.EscapeDataString(contact.KeyId)}/{Uri.EscapeDataString(contact.DeviceId)}",
                "lookup_route", new { owner_key_id = contact.KeyId, device_id = contact.DeviceId }, identity.IdentityJson,
                identity.KeyId, Guid.NewGuid().ToString("N"), cancellationToken).ConfigureAwait(false);
            var endpoint = EnvelopeHaProtocol.RouteEndpoint(response, contact.KeyId, contact.DeviceId, DateTimeOffset.UtcNow.ToUnixTimeMilliseconds());
            if (endpoint is null || !_p2pCooldown.CanAttempt(contact.KeyId, endpoint.P2pTicket)) return null;
            ticket = endpoint.P2pTicket;
            // A route from the authenticated relay only selects transport. The
            // original ciphertext/id remain fixed, and only the contact's signed
            // recipient result can establish delivery at this new address.
            var ack = await _p2p.SendEnvelopeAsync(ticket, DecodeBase64Url(envelopeBase64), envelopeId,
                cancellationToken: cancellationToken).ConfigureAwait(false);
            if (ack.EnvelopeId != envelopeId) throw new InvalidDataException("P2P 路由回执信封 ID 不匹配。");
            if (await ApplyP2pResultsCoreAsync(ack, contact.ContactJson, cancellationToken).ConfigureAwait(false))
            {
                _p2pCooldown.RecordSuccess(contact.KeyId, ticket);
                return new("server_route_p2p_v2", _state.PendingEnvelopes.Single(item => item.EnvelopeId == envelopeId).DeliveryState,
                    "已通过更新后的 P2P 路由验证并保存收件方签名结果。");
            }
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }
        catch { if (ticket is not null) _p2pCooldown.RecordFailure(contact.KeyId, ticket); }
        return null;
    }

    private async Task<IReadOnlyList<string>?> SignCompletedFileResultBundleCoreAsync(string envelopeId, string senderKeyId, CancellationToken cancellationToken)
    {
        var current = _state.RecipientResultOutbox.FirstOrDefault(item => item.EnvelopeId == envelopeId &&
            item.SenderKeyId == senderKeyId && item.RecipientKeyId == RequireIdentity().KeyId);
        if (current is not { Outcome: HaDeliveryState.Delivered, LogicalMessageId: not null } ||
            !current.LogicalMessageId.StartsWith("inbound-file:", StringComparison.Ordinal)) return null;
        var bundle = new List<string>();
        foreach (var part in _state.RecipientResultOutbox.Where(item => item.SenderKeyId == current.SenderKeyId &&
                     item.RecipientKeyId == current.RecipientKeyId && item.LogicalMessageId == current.LogicalMessageId &&
                     item.Outcome == HaDeliveryState.Delivered).Take(64).ToArray())
        {
            var signed = await SignRecipientResultCoreAsync(part.EnvelopeId, cancellationToken, part.SenderKeyId).ConfigureAwait(false);
            if (signed is not null) bundle.Add(signed);
        }
        return bundle;
    }

    private async Task<OwnedIntroSession> PublishHaIntroAsync(ulong ttlSeconds, CancellationToken cancellationToken)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            var identity = RequireIdentity();
            var bundle = _native.CreateIntroBundle(identity.IdentityJson, _state.DeviceId, _state.CurrentP2pTicket ?? "", ttlSeconds);
            var sessionId = "session-" + Guid.NewGuid().ToString("N");
            var server = RequireHaServerCore();
            var result = await SendHaAuthorizedCoreAsync($"v2/intro-sessions/{sessionId}", "intro_publish",
                new { session_id = sessionId, owner_bundle = EnvelopeHaProtocol.Element(bundle.BundleJson) }, identity.IdentityJson, identity.KeyId, sessionId, cancellationToken).ConfigureAwait(false);
            VerifyHaMutationResponse(result);
            return new(sessionId, server.ActiveBaseUri!.AbsoluteUri, bundle, checked((long)bundle.ExpiresAtUnixMs));
        }
        finally { _gate.Release(); }
    }

    private async Task<Models.IntroBundleSummary> RespondHaIntroAsync(string sessionId, string serverUrl, ulong ttlSeconds,
        CancellationToken cancellationToken)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            await VerifyHaIntroEndpointCoreAsync(serverUrl, cancellationToken).ConfigureAwait(false);
            var identity = RequireIdentity();
            var bundle = _native.CreateIntroBundle(identity.IdentityJson, _state.DeviceId, _state.CurrentP2pTicket ?? "", ttlSeconds);
            var result = await SendHaAuthorizedCoreAsync($"v2/intro-sessions/{sessionId}/response", "intro_respond",
                new { session_id = sessionId, responder_bundle = EnvelopeHaProtocol.Element(bundle.BundleJson) },
                identity.IdentityJson, identity.KeyId, Guid.NewGuid().ToString("N"), cancellationToken).ConfigureAwait(false);
            VerifyHaMutationResponse(result);
            return bundle;
        }
        finally { _gate.Release(); }
    }

    private async Task<IntroSessionResponse?> PollHaIntroAsync(string sessionId, string serverUrl, CancellationToken cancellationToken)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            await VerifyHaIntroEndpointCoreAsync(serverUrl, cancellationToken).ConfigureAwait(false);
            var identity = RequireIdentity();
            var response = EnvelopeHaProtocol.Element(await SendHaAuthorizedCoreAsync($"v2/intro-sessions/{sessionId}/response", "intro_lookup",
                new { session_id = sessionId }, identity.IdentityJson, identity.KeyId, Guid.NewGuid().ToString("N"), cancellationToken).ConfigureAwait(false));
            if (response.GetProperty("session_id").GetString() != sessionId || response.GetProperty("owner_key_id").GetString() != identity.KeyId)
                throw new InvalidDataException("互加会话身份不匹配。");
            if (!response.TryGetProperty("responder_bundle", out var result) || result.ValueKind == JsonValueKind.Null) return null;
            var verified = _native.VerifyIntroBundle(result.GetRawText());
            if (verified.KeyId == identity.KeyId) throw new InvalidDataException("互加响应不能来自本机身份。");
            return new(sessionId, verified);
        }
        finally { _gate.Release(); }
    }

    private async Task VerifyHaIntroEndpointCoreAsync(string url, CancellationToken cancellationToken)
    {
        var server = RequireHaServerCore();
        await server.DiscoverAsync(cancellationToken: cancellationToken).ConfigureAwait(false);
        var config = EnvelopeHaProtocol.Deserialize<HaClusterConfig>(server.ConfigJson!);
        if (!config.BusinessNodes.Any(node => new Uri(node.PublicUrl.TrimEnd('/') + "/") == new Uri(url.TrimEnd('/') + "/")))
            throw new InvalidDataException("互加邀请包含未授权的服务器地址。");
    }

    private static void VerifyHaMutationResponse(string json)
    {
        var result = EnvelopeHaProtocol.Element(json);
        if (result.GetProperty("protocol_version").GetInt32() != 2 || result.GetProperty("status").GetString() != "replicated" ||
            HaSequence.Parse(result.GetProperty("commit_index").GetString()!) <= 0)
            throw new InvalidDataException("写入尚未获得主备提交确认。");
    }

    private EnvelopeHaServerClient RequireHaServerCore() => _haServer ??= new(_native,
        _haTrust ?? throw new InvalidOperationException("发行包没有 HA 信任配置。"),
        _state.HaClusterConfigJson, _state.HaClusterWatermarks.SingleOrDefault(),
        async (config, watermark, token) =>
        {
            var previousConfig = _state.HaClusterConfigJson;
            var previous = _state.HaClusterWatermarks.ToArray();
            _state.HaClusterConfigJson = config;
            _state.HaClusterWatermarks.Clear(); _state.HaClusterWatermarks.Add(watermark);
            try { await PersistCoreAsync(token).ConfigureAwait(false); }
            catch
            {
                _state.HaClusterConfigJson = previousConfig;
                _state.HaClusterWatermarks.Clear(); _state.HaClusterWatermarks.AddRange(previous);
                throw;
            }
        }, _haTransport) { TimingForVerification = TimingForVerification };

    private object StoreBody(PendingEnvelopeRecord pending, string identityJson) => new
    {
        binding = EnvelopeHaProtocol.Binding(pending),
        sender_contact = EnvelopeHaProtocol.Element(_native.ContactFromIdentity(identityJson)),
        envelope_b64 = pending.EnvelopeBase64.TrimEnd('='),
        created_at = EnvelopeHaProtocol.Decimal(pending.CreatedAtUnixMs),
    };

    private async Task<DeliveryResult> DeliverHaEnvelopeCoreAsync(Models.StoredContact contact, string envelopeId,
        CancellationToken cancellationToken, (object Body, Task<string> Request)? started = null, bool retry = false,
        Action<object, Task<string>>? deferMailbox = null)
    {
        var pending = _state.PendingEnvelopes.Single(item => item.EnvelopeId == envelopeId);
        var ha = pending.Ha ?? throw new InvalidDataException("待发项没有固定 v2 身份。");
        if (started is null && DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() >= ha.NotAfterUnixMs)
            return new("local", DeliveryState.Pending, "保存期限已过，保留原操作记录等待对账。");
        try
        {
            if (HasMultiDeviceAccount && (retry || HasDeviceRoutes))
            {
                var version = await ValidateRetryDeviceCoreAsync(pending, contact, cancellationToken).ConfigureAwait(false);
                if (started is null && HasDeviceRoutes &&
                    pending.DevicePair is not null && MultiDeviceNow < ha.NotAfterUnixMs)
                {
                    if (await TryDeviceRouteCoreAsync(pending, contact, version, DeviceRouteLoopbackPortForVerification, cancellationToken)
                        .ConfigureAwait(false) is { } routed) return routed;
                    if (RecheckDeviceRouteCore(pending, contact) is { } received) return received;
                    // A missing ACK is not proof of non-delivery. A directory
                    // change while waiting must fence the mailbox fallback.
                    await ValidateRetryDeviceCoreAsync(pending, contact, cancellationToken).ConfigureAwait(false);
                    if (RecheckDeviceRouteCore(pending, contact) is { } settled) return settled;
                }
                if (MultiDeviceNow >= ha.NotAfterUnixMs)
                    return new("local", DeliveryState.Pending, "保存期限已过，保留原操作记录等待对账。");
            }
            var server = RequireHaServerCore();
            var identity = RequireIdentity();
            // The normal direct path and both roster fences run before dispatch.
            // Only the HTTP transfer can overlap the next child's route lookup.
            // No completion is reported or persisted until the response is verified.
            if (deferMailbox is not null && started is null && !retry)
            {
                var body = StoreBody(pending, identity.IdentityJson);
                if (server.TryStartStore(body, identity.IdentityJson, identity.KeyId, ha.OperationId,
                    cancellationToken, out _) is { } transfer)
                {
                    deferMailbox(body, transfer);
                    Timing("routed_store_dispatched");
                    return new("pending", DeliveryState.Pending, "等待中继返回当前设备的存储回执。");
                }
            }
            var response = started is { } prior
                ? await server.FinishStoreAsync(prior.Request, prior.Body, identity.IdentityJson, identity.KeyId, ha.OperationId, cancellationToken).ConfigureAwait(false)
                : await SendHaAuthorizedCoreAsync("v2/envelopes", "store_envelope", StoreBody(pending, identity.IdentityJson),
                    identity.IdentityJson, identity.KeyId, ha.OperationId, cancellationToken).ConfigureAwait(false);
            Timing("receipt_start");
            await ApplyHaReceiptCoreAsync(envelopeId, response, cancellationToken).ConfigureAwait(false);
            Timing("receipt_done");
            return new("server_mailbox_v2", DeliveryState.ServerMailbox,
                _state.PendingEnvelopes.Single(item => item.EnvelopeId == envelopeId).Ha!.StorageState == HaStorageState.Replicated
                    ? "主备已可靠保存，等待收件方接收。" : "单节点暂存，等待恢复可靠保存。");
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }
        catch (Exception error)
        {
            return await CompleteOutboundDeliveryCoreAsync(envelopeId,
                new("pending", DeliveryState.Pending, error.Message), cancellationToken).ConfigureAwait(false);
        }
    }

    private Task ApplyHaReceiptCoreAsync(string envelopeId, string receiptJson, CancellationToken cancellationToken) =>
        UpdateHaReceiptCoreAsync(envelopeId, receiptJson, null, cancellationToken);

    // Only a contiguous run of already successful HTTP requests can share a
    // write. No discovery, retry, new I/O or notification during this edit.
    private async Task<bool> TryCommitReadyStoresCoreAsync(OutboundWorkItem[] batch,
        (object Body, Task<string> Request)?[] started, int start, int end, CancellationToken cancellationToken)
    {
        await using var changes = new DeliveryStatusBatch(this, cancellationToken);
        try
        {
            for (var i = start; i < end; i++)
            {
                cancellationToken.ThrowIfCancellationRequested();
                var response = await started[i]!.Value.Request.ConfigureAwait(false);
                Timing("receipt_start");
                await UpdateHaReceiptCoreAsync(batch[i].EnvelopeId, response, changes, cancellationToken).ConfigureAwait(false);
            }
            cancellationToken.ThrowIfCancellationRequested();
            await changes.FlushAsync().ConfigureAwait(false);
            return true;
        }
        catch
        {
            // Restore the entire run before replaying these same completed
            // tasks individually. One bad proof cannot hide a good sibling.
            changes.Rollback();
            cancellationToken.ThrowIfCancellationRequested();
            return false;
        }
    }

    private async Task UpdateHaReceiptCoreAsync(string envelopeId, string receiptJson,
        DeliveryStatusBatch? batch, CancellationToken cancellationToken)
    {
        var index = _state.PendingEnvelopes.FindIndex(item => item.EnvelopeId == envelopeId);
        var pending = _state.PendingEnvelopes[index];
        var ha = pending.Ha!;
        var server = RequireHaServerCore();
        var receipt = new EnvelopeHaProtocol(_native).VerifyReceipt(server.ConfigJson!, receiptJson, EnvelopeHaProtocol.Binding(pending), _haTrust!.AdminPublic);
        Timing("receipt_verified");
        var storage = receipt.GetProperty("storage_state").GetString() switch
        {
            "replicated" => HaStorageState.Replicated,
            "staged_single" => HaStorageState.StagedSingle,
            _ => throw new InvalidDataException("服务端未提供持久化保存证据。"),
        };
        var expiry = receipt.GetProperty("delivery_state").GetString() == "expired" && (int)ha.StorageState <= (int)storage &&
            DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() >= ha.NotAfterUnixMs &&
            ha.DeliveryState is not (HaDeliveryState.Delivered or HaDeliveryState.Rejected);
        var updated = pending with
        {
            Ha = ha with
            {
                StorageState = (HaStorageState)Math.Max((int)ha.StorageState, (int)storage),
                CommitReceiptJson = ha.StorageState > storage ? ha.CommitReceiptJson : receiptJson,
                DeliveryState = expiry ? HaDeliveryState.Expired : ha.DeliveryState,
                ExpiryReceiptJson = expiry ? receiptJson : ha.ExpiryReceiptJson,
            },
            DeliveryState = pending.Ha!.DeliveryState is HaDeliveryState.Delivered or HaDeliveryState.Rejected
                ? pending.DeliveryState : DeliveryState.ServerMailbox,
            NextAttemptAtUnixMs = null,
            LastError = null,
        };
        if (updated == pending) return;
        var messagesBefore = _state.Messages.ToArray();
        batch?.Capture();
        _state.PendingEnvelopes[index] = updated;
        try
        {
            RefreshLogicalMessageDeliveryCore(pending.LogicalMessageId ?? envelopeId);
            if (batch is null) await PersistCoreAsync(cancellationToken).ConfigureAwait(false);
        }
        catch
        {
            _state.PendingEnvelopes[index] = pending;
            _state.Messages.Clear(); _state.Messages.AddRange(messagesBefore);
            throw;
        }
    }

    // A status page or already received store replies can share one atomic
    // slot. Flush before any new network side effect, yield or notification.
    private sealed class DeliveryStatusBatch(EnvelopeClientEngine engine, CancellationToken token) : IAsyncDisposable
    {
        private (PendingEnvelopeRecord[] Pending, ChatMessageRecord[] Messages, string? Cursor)? _before;

        public bool HasChanges => _before is not null;

        public void Capture() => _before ??= (engine._state.PendingEnvelopes.ToArray(),
            engine._state.Messages.ToArray(), engine._state.HaDeliveryPollCursor);

        public async ValueTask FlushAsync()
        {
            if (_before is null) return;
            try { await engine.PersistCoreAsync(token).ConfigureAwait(false); }
            catch { Rollback(); throw; }
            _before = null;
        }

        public void Rollback()
        {
            if (_before is not { } before) return;
            _before = null;
            var state = engine._state;
            state.PendingEnvelopes.Clear(); state.PendingEnvelopes.AddRange(before.Pending);
            state.Messages.Clear(); state.Messages.AddRange(before.Messages);
            state.HaDeliveryPollCursor = before.Cursor;
        }

        // Preserve prior independently verified items if a later item fails.
        public ValueTask DisposeAsync() => FlushAsync();
    }

    private sealed record CheckedMailboxItem(HaEnvelopeBinding Binding, string Opaque, long NotAfter);
    private sealed class SingleImportRequiredException : Exception { }

    // Only a full same-sender group may overlap two independent HTTP reads.
    // The fifth lookup always runs after four accepted responses. A changed
    // directory, renewed authority or retried transfer ends overlap for this
    // entire group. Never carry a task across a commit, page or gate release.
    private async Task<(int Accepted, bool Continue)> ReadInboxPairAsync(CheckedMailboxItem[] group,
        int index, JsonElement[] rosters, Func<bool> shouldYield, CancellationToken token)
    {
        if (_haServer is not { } server || DeviceRosterLookupForVerification is not null ||
            _state.PendingAccountRecovery is not null || _state.PendingDeviceLink is not null ||
            _state.MultiDeviceAccount is not { RosterPublished: true, RosterPublicationOperationId: null } account)
            return (0, false);
        var identity = RequireIdentity();
        var ownRoster = account.OwnRosterJson;
        var ownVersion = account.OwnRosterObjectVersion;
        var advanced = false;
        bool Unchanged() => !advanced && ReferenceEquals(identity, _state.Identity) &&
            ReferenceEquals(account, _state.MultiDeviceAccount) && account.RosterPublished &&
            account.RosterPublicationOperationId is null && ownVersion == account.OwnRosterObjectVersion &&
            ownRoster == account.OwnRosterJson && group[index].NotAfter > MultiDeviceNow &&
            group[index + 1].NotAfter > MultiDeviceNow;
        if (!Unchanged() || shouldYield()) return (0, false);

        using var stop = CancellationTokenSource.CreateLinkedTokenSource(token);
        var reads = new EnvelopeHaServerClient.InboxRosterRead?[2];
        var accepted = 0;
        var next = 0;
        var canContinue = true;
        Exception? discardedFailure = null;

        async Task DrainAsync()
        {
            stop.Cancel();
            for (; next < reads.Length && reads[next] is { } unused; next++)
            {
                await ((Task)unused.Response).ConfigureAwait(ConfigureAwaitOptions.SuppressThrowing);
                server.ObserveInboxRoster(unused);
                discardedFailure ??= unused.Response.Exception?.InnerException;
                Timing(unused.Response.IsFaulted ? "roster_discard_failed" : "roster_discard");
            }
        }

        void CheckDiscarded()
        {
            token.ThrowIfCancellationRequested();
            // An obsolete lookup cannot grant or revoke authority. In particular,
            // do not immediately repeat a throttled or upgrade-required read via
            // the single-item fallback. Leave the mailbox untouched for recovery.
            if (discardedFailure is not null)
                throw new IOException("已作废的并发名单查询失败，本批等待后续同步。", discardedFailure);
        }

        try
        {
            for (var offset = 0; offset < reads.Length; offset++)
            {
                token.ThrowIfCancellationRequested();
                if (shouldYield() || !Unchanged()) break;
                var started = server.TryStartInboxRoster(group[index + offset].Binding, identity.IdentityJson,
                    identity.KeyId, stop.Token);
                if (started is null) break;
                reads[offset] = started;
                if (started.Response.IsFaulted || started.Response.IsCanceled) break;
            }

            while (next < reads.Length && reads[next] is { } read)
            {
                token.ThrowIfCancellationRequested();
                if (shouldYield() || !Unchanged()) break;
                // Inspect completion without consuming the error. The original
                // task, body and operation ID go to SendCoreAsync below.
                await ((Task)read.Response).ConfigureAwait(ConfigureAwaitOptions.SuppressThrowing);
                server.ObserveInboxRoster(read);
                token.ThrowIfCancellationRequested();
                if (shouldYield() || !Unchanged()) break;
                var failed = !read.Response.IsCompletedSuccessfully;
                if (!failed && !server.CurrentRosterLeader(read)) break;
                next++;
                if (failed)
                {
                    // Finish the sibling before retrying or changing leadership.
                    await DrainAsync().ConfigureAwait(false);
                    CheckDiscarded();
                }
                var i = index + accepted;
                rosters[i] = await ReadMultiDeviceRosterCoreAsync(read.Binding.SenderKeyId, token,
                    byDevice: true, resolvePublicationConflict: false, started: read,
                    onAdvance: () => advanced = true).ConfigureAwait(false);
                accepted++;
                if (failed || !Unchanged() || !server.CurrentRosterLeader(read) ||
                    rosters[i].GetRawText() != rosters[0].GetRawText())
                {
                    canContinue = false;
                    break;
                }
            }
        }
        catch (Exception primary) when (primary is EnvelopeHaServerException ||
            primary is not (OperationCanceledException or IOException or UnauthorizedAccessException))
        {
            // A malformed first response normally triggers individual checks.
            // An observed sibling failure must also prevent that fallback.
            await DrainAsync().ConfigureAwait(false);
            CheckDiscarded();
            throw;
        }
        finally
        {
            await DrainAsync().ConfigureAwait(false);
        }
        CheckDiscarded();
        return (accepted, canContinue && accepted == 2);
    }

    // Coalesce only the atomic business commit. Every envelope still needs
    // its own fresh roster, verified receipt, identity, counter and deadline.
    // Finish all network work (including any durable directory advancement)
    // before exposing any uncommitted message to another persistence path.
    private async Task<bool> TryCommitInboxTextsAsync(CheckedMailboxItem[] group, Func<bool> shouldYield,
        CancellationToken token)
    {
        if (_state.MultiDeviceAccount is not { } account || _state.InboundFileTransfers.Count != 0) return false;
        var sender = group[0].Binding.SenderKeyId;
        var ids = new HashSet<string>(StringComparer.Ordinal);
        if (group.Any(row => row.Binding.SenderKeyId != sender || !ids.Add(row.Binding.EnvelopeId) ||
            row.NotAfter <= DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() ||
            AlreadyAppliedToAccount(account, _state.RecipientResultOutbox, row.Binding, row.NotAfter)))
            return false;

        var rosters = new JsonElement[group.Length];
        var overlap = group.Length == 5;
        for (var i = 0; i < group.Length; i++)
        {
            if (shouldYield()) return false;
            token.ThrowIfCancellationRequested();
            try
            {
                if (overlap && i is 0 or 2)
                {
                    var pair = await ReadInboxPairAsync(group, i, rosters, shouldYield, token).ConfigureAwait(false);
                    overlap = pair.Continue;
                    if (pair.Accepted > 0)
                    {
                        i += pair.Accepted - 1;
                        if (rosters[i].GetRawText() != rosters[0].GetRawText()) return false;
                        continue;
                    }
                    token.ThrowIfCancellationRequested();
                    if (shouldYield()) return false;
                }
                rosters[i] = await LookupMultiDeviceRosterCoreAsync(sender, token, byDevice: true).ConfigureAwait(false);
            }
            catch (Exception error) when (error is EnvelopeHaServerException ||
                error is not (OperationCanceledException or IOException or UnauthorizedAccessException) &&
                error is CryptographicException or Native.EnvelopeNativeException or JsonException or InvalidDataException or HttpRequestException)
            {
                // A directory error can be specific to this item. Revalidate
                // individually for the normal rejection or deferral decision.
                return false;
            }
            if (i > 0 && rosters[i].GetRawText() != rosters[0].GetRawText()) return false;
        }
        if (shouldYield()) return false;
        var snapshot = CaptureInboundStateSnapshotCore();
        var staged = new List<EnvelopeImportResult>(group.Length);
        var saving = false;
        try
        {
            for (var i = 0; i < group.Length; i++)
            {
                token.ThrowIfCancellationRequested();
                var (binding, opaque, deadline) = group[i];
                if (deadline <= DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()) throw new SingleImportRequiredException();
                var result = await ImportMultiDeviceEnvelopeCoreAsync(opaque.Trim(), sender, token,
                    freshBatchRoster: rosters[i]).ConfigureAwait(false);
                ValidateImportedBinding(result, sender, binding.EnvelopeId, deadline);
                if (result.Duplicate || result.Message.IsHidden) throw new SingleImportRequiredException();
                staged.Add(result);
            }
            token.ThrowIfCancellationRequested();
            saving = true;
            await PersistCoreAsync(token).ConfigureAwait(false);
        }
        catch (Exception error)
        {
            RollbackInboundMutationCore(snapshot);
            if (saving || error is not (SingleImportRequiredException or CryptographicException or Native.EnvelopeNativeException
                or JsonException or InvalidDataException or KeyNotFoundException or InvalidOperationException
                or FormatException or OverflowException or ArgumentException)) throw;
            // No network, file or signature side effects in this text-only
            // staging path. Classify malformed or mixed batches individually.
            return false;
        }
        Timing("pull_batch_committed");
        foreach (var result in staged)
        {
            Timing("pull_imported");
            NotifyInboxCommitted(result);
        }
        return true;
    }

    private async Task<MailboxSyncResult> SynchronizeHaCoreAsync(bool allowSendYield, CancellationToken cancellationToken)
    {
        var fetched = 0; var imported = 0; var duplicates = 0; var resultsSent = 0; var deliveredUpdated = 0; var quarantined = 0;
        Exception? resultFailure = null;
        // Only stop at transaction boundaries. Never retain a response or
        // signed request across the gate release. A partial page keeps its
        // original cursor and is fetched and verified afresh on resumption.
        bool ShouldYield() => allowSendYield && TextSendQueued && resultFailure is null;
        MailboxSyncResult YieldForSend()
        {
            Timing("sync_yield");
            cancellationToken.ThrowIfCancellationRequested();
            RaiseStateChanged();
            return new(fetched, imported, duplicates, resultsSent, deliveredUpdated, quarantined) { YieldedForSend = true };
        }
        if (ShouldYield()) return YieldForSend();
        var server = RequireHaServerCore();
        var identity = RequireIdentity();
        try { await server.DiscoverAsync(cancellationToken: cancellationToken).ConfigureAwait(false); }
        catch (EnvelopeHaServerClient.DisconnectedException error) when (allowSendYield)
        {
            cancellationToken.ThrowIfCancellationRequested();
            throw new AutomaticSyncDisconnectedException(error);
        }
        if (_state.MultiDeviceAccount is not null)
        {
            if (ShouldYield()) return YieldForSend();
            await EnsureMultiDeviceRosterCoreAsync(cancellationToken).ConfigureAwait(false);
            if (ShouldYield()) return YieldForSend();
            if (HasDeviceRoutes)
            {
                try
                {
                    await _p2p.StartAsync(_state.DeviceId, ImportP2pEnvelopeAsync, cancellationToken: cancellationToken).ConfigureAwait(false);
                    await RegisterHaRouteCoreAsync(cancellationToken).ConfigureAwait(false);
                }
                catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }
                catch (Exception e)
                {
                    await LogAsync("warn", "device_route_unavailable", new Dictionary<string, object?>
                        { ["error"] = e.GetType().Name }, cancellationToken).ConfigureAwait(false);
                }
            }
            await StageMultiDeviceContactSyncCoreAsync(cancellationToken).ConfigureAwait(false);
            if (ShouldYield()) return YieldForSend();
            await StageMultiDeviceReadSyncCoreAsync(cancellationToken).ConfigureAwait(false);
        }
        else await RegisterHaRouteCoreAsync(cancellationToken).ConfigureAwait(false);
        var continuing = CanContinueResults(_receiptContinuation, Environment.TickCount64, identity.KeyId,
            allowSendYield && _state.MultiDeviceAccount is not null, _state.HaMailboxCursor is null,
            _state.RecipientResultOutbox);
        _receiptContinuation = null;
        if (continuing) Timing("sync_receipt_continuation");
        // Server caps page bytes. Cursor advances past deferred entries and is
        // durable so a large transfer cannot block later causal prerequisites.
        for (var page = 0; !continuing && page < 50; page++)
        {
        if (ShouldYield()) return YieldForSend();
        var response = EnvelopeHaProtocol.Element(await SendHaAuthorizedCoreAsync($"v2/mailbox/{Uri.EscapeDataString(identity.KeyId)}/pull",
            "pull_mailbox", new { limit = 50, cursor = _state.HaMailboxCursor }, identity.IdentityJson, identity.KeyId, Guid.NewGuid().ToString("N"), cancellationToken).ConfigureAwait(false));
        if (response.GetProperty("protocol_version").GetInt32() != 2) throw new InvalidDataException("不支持的 mailbox 版本。");
        foreach (var chunk in response.GetProperty("items").EnumerateArray().Chunk(_state.MultiDeviceAccount is null ? 1 : 5))
        {
            if (ShouldYield()) return YieldForSend();
            var group = chunk.Select(item =>
            {
                var binding = EnvelopeHaProtocol.Deserialize<HaEnvelopeBinding>(item.GetProperty("binding").GetRawText());
                if (binding.RecipientKeyId != identity.KeyId) throw new InvalidDataException("mailbox 收件人不匹配。");
                var opaque = item.GetProperty("envelope_b64").GetString()!;
                if (HaOutboundState.Hash(opaque) != binding.EnvelopeSha256) throw new InvalidDataException("mailbox 正文 hash 不匹配。");
                new EnvelopeHaProtocol(_native).VerifyReceipt(server.ConfigJson!, item.GetProperty("receipt").GetRawText(), binding, _haTrust!.AdminPublic);
                var notAfter = checked((long)HaSequence.Parse(binding.NotAfter));
                return new CheckedMailboxItem(binding, opaque, notAfter);
            }).ToArray();
            if (group.Length > 1 && await TryCommitInboxTextsAsync(group, ShouldYield, cancellationToken).ConfigureAwait(false))
            {
                imported += group.Length;
                fetched += group.Length;
                continue;
            }
            foreach (var (binding, opaque, notAfter) in group)
            {
                if (ShouldYield()) return YieldForSend();
                fetched++;
                if (notAfter <= DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()) continue;
                // Until results are replicated, later pulls may repeat the same
                // ciphertext. Skip work only for exact, durably applied messages
                // after the body hash and HA receipt were verified above.
                if (_state.MultiDeviceAccount is { } account &&
                    AlreadyAppliedToAccount(account, _state.RecipientResultOutbox, binding, notAfter))
                {
                    duplicates++;
                    continue;
                }
                try
                {
                    var result = await ImportEnvelopeAndPersistCoreAsync(opaque, binding.SenderKeyId, cancellationToken, binding.EnvelopeId, notAfter).ConfigureAwait(false);
                    Timing(result.Duplicate ? "pull_duplicate" : "pull_imported");
                    if (result.Duplicate) duplicates++; else imported++;
                }
                catch (Exception error) when (error is not OperationCanceledException && TryClassifyPermanentMailboxPoison(error, out _))
                {
                    var resultsSnapshot = _state.RecipientResultOutbox.ToArray();
                    StageRejectedHaResultCore(binding, "INVALID_ENVELOPE");
                    try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
                    catch
                    {
                        _state.RecipientResultOutbox.Clear();
                        _state.RecipientResultOutbox.AddRange(resultsSnapshot);
                        throw;
                    }
                    quarantined++;
                }
                catch (Exception error) when (error is EnvelopeHaServerException ||
                    error is not (OperationCanceledException or IOException or UnauthorizedAccessException))
                {
                    var snapshot = _state.DeferredMailboxEnvelopes.ToArray();
                    var resultsSnapshot = _state.RecipientResultOutbox.ToArray();
                    if (StageDeferredMailboxEnvelopeCore(binding.EnvelopeId, binding.SenderKeyId, opaque,
                        ("CAUSAL_PREREQUISITE", error.Message), DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(), notAfter))
                    {
                        if (!_state.RecipientResultOutbox.Any(value => value.EnvelopeId == binding.EnvelopeId && value.SenderKeyId == binding.SenderKeyId && value.RecipientKeyId == binding.RecipientKeyId))
                            _state.RecipientResultOutbox.Add(new(binding.SenderKeyId, binding.RecipientKeyId, binding.EnvelopeId,
                                binding.EnvelopeSha256, HaDeliveryState.Deferred, "CAUSAL_PREREQUISITE", DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(),
                                Guid.NewGuid().ToString("N"), "1", BusinessApplied: false));
                        try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
                        catch
                        {
                            _state.DeferredMailboxEnvelopes.Clear(); _state.DeferredMailboxEnvelopes.AddRange(snapshot);
                            _state.RecipientResultOutbox.Clear(); _state.RecipientResultOutbox.AddRange(resultsSnapshot);
                            throw;
                        }
                    }
                }
            }
        }
        var previousCursor = _state.HaMailboxCursor;
        _state.HaMailboxCursor = response.TryGetProperty("next_cursor", out var cursor) && cursor.ValueKind == JsonValueKind.String ? cursor.GetString() : null;
        if (_state.HaMailboxCursor != previousCursor)
        {
            try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
            catch { _state.HaMailboxCursor = previousCursor; throw; }
        }
        if (_state.HaMailboxCursor is null) break;
        }
        if (ShouldYield()) return YieldForSend();
        var deferred = await RetryDeferredMailboxCoreAsync(cancellationToken).ConfigureAwait(false);
        imported += deferred.Imported; duplicates += deferred.Duplicates; quarantined += deferred.Quarantined;
        var retryResultBefore = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - 30_000;
        // Re-pulling an entire backlog for every 20 confirmations is quadratic.
        // Let a fast automatic pass drain several groups. A slow link keeps the
        // original first group, and a queued send still yields between requests.
        var resultLimit = allowSendYield && _state.MultiDeviceAccount is not null && (continuing || fetched > ResultBatchSize)
            ? MaxAutomaticResults : ResultBatchSize;
        var due = _state.RecipientResultOutbox.Where(item => !item.Replicated && item.RecipientKeyId == identity.KeyId &&
                         (item.LastSentAtUnixMs is null || item.LastSentAtUnixMs <= retryResultBefore))
                     .OrderBy(item => item.LastSentAtUnixMs ?? 0).Take(resultLimit).ToArray();
        var resultStart = Environment.TickCount64;
        for (var next = 0; next < due.Length; next++)
        {
            if (ShouldYield()) return YieldForSend();
            cancellationToken.ThrowIfCancellationRequested();
            if (next >= ResultBatchSize && (resultFailure is not null ||
                Environment.TickCount64 - resultStart >= AutomaticResultBudgetMs)) break;
            // Retry an already durable prefix before preparing any new results.
            if (_state.MultiDeviceAccount is not null && due[next].SignedResultJson is null && next + 1 < due.Length)
            {
                if (!await PersistResultSignaturesAsync(due, next, ShouldYield, cancellationToken).ConfigureAwait(false))
                    return YieldForSend();
            }
            var descriptor = due[next];
            var signed = descriptor.SignedResultJson ?? await SignRecipientResultCoreAsync(
                descriptor.EnvelopeId, cancellationToken, descriptor.SenderKeyId).ConfigureAwait(false);
            if (ShouldYield()) return YieldForSend();
            cancellationToken.ThrowIfCancellationRequested();
            if (signed is null) continue;
            // Keep end-to-end evidence even after upload; server acceptance is
            // not proof that both business replicas have the terminal index.
            var replicated = false;
            try
            {
                var resultReply = EnvelopeHaProtocol.Element(await SendHaAuthorizedCoreAsync($"v2/mailbox/{Uri.EscapeDataString(identity.KeyId)}/results", "record_result",
                    new { result = EnvelopeHaProtocol.Element(signed), recipient_contact = EnvelopeHaProtocol.Element(_native.ContactFromIdentity(identity.IdentityJson)) },
                    identity.IdentityJson, identity.KeyId, descriptor.ResultId, cancellationToken).ConfigureAwait(false));
                if (resultReply.GetProperty("protocol_version").GetInt32() != 2)
                    throw new InvalidDataException("接收结果提交版本无效。");
                replicated = resultReply.GetProperty("status").GetString() == "replicated" &&
                    resultReply.TryGetProperty("commit_index", out var commit) && commit.ValueKind == JsonValueKind.String &&
                    HaSequence.Parse(commit.GetString()!) > 0;
                resultsSent++;
            }
            catch (EnvelopeHaServerException error) when (error.Code is "ID_CONFLICT" or "EXPIRED" or "INVALID_TRANSITION")
            {
                // Advance this descriptor's retry deadline so one bad binding
                // cannot starve unrelated receipts or the outbound poll.
                resultFailure ??= error;
            }
            var index = _state.RecipientResultOutbox.FindIndex(item => item.ResultId == descriptor.ResultId);
            if (index >= 0)
            {
                var previous = _state.RecipientResultOutbox[index];
                _state.RecipientResultOutbox[index] = previous with
                { LastSentAtUnixMs = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(), Replicated = replicated };
                try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
                catch { _state.RecipientResultOutbox[index] = previous; throw; }
            }
        }
        if (ShouldYield()) return YieldForSend();
        var pending = HaDeliveryPolling.Select(_state.PendingEnvelopes, _state.HaDeliveryPollCursor, out var requiresCursor);
        if (pending.Length > 0)
        {
            Timing(requiresCursor ? "poll_multi_page" : "poll_single_page");
            var statuses = EnvelopeHaProtocol.Element(await SendHaAuthorizedCoreAsync($"v2/delivery/{Uri.EscapeDataString(identity.KeyId)}/status", "delivery_status",
                new { bindings = pending.Select(EnvelopeHaProtocol.Binding).ToArray() }, identity.IdentityJson, identity.KeyId,
                Guid.NewGuid().ToString("N"), cancellationToken).ConfigureAwait(false));
            await using var batch = new DeliveryStatusBatch(this, cancellationToken);
            var retriedDelivery = false;
            foreach (var item in statuses.GetProperty("items").EnumerateArray())
            {
                if (ShouldYield())
                {
                    await batch.FlushAsync().ConfigureAwait(false);
                    return YieldForSend();
                }
                var binding = EnvelopeHaProtocol.Deserialize<HaEnvelopeBinding>(item.GetProperty("binding").GetRawText());
                var original = pending.SingleOrDefault(value => value.EnvelopeId == binding.EnvelopeId);
                if (original is null || EnvelopeHaProtocol.Binding(original) != binding) throw new InvalidDataException("状态响应绑定不匹配。");
                if (item.TryGetProperty("receipt", out var receipt) && receipt.ValueKind == JsonValueKind.Object)
                    await UpdateHaReceiptCoreAsync(original.EnvelopeId, receipt.GetRawText(), batch, cancellationToken).ConfigureAwait(false);
                if (item.TryGetProperty("result", out var result) && result.ValueKind == JsonValueKind.Object)
                {
                    var contact = ResolvePendingRecipient(original);
                    if (contact is not null && await UpdateRecipientResultCoreAsync(original.EnvelopeId, result.GetRawText(), contact.ContactJson, batch, cancellationToken).ConfigureAwait(false))
                        deliveredUpdated++;
                }
                else if (receipt.ValueKind != JsonValueKind.Object &&
                    DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() < original.Ha!.NotAfterUnixMs &&
                    !(original.NextAttemptAtUnixMs > DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()))
                {
                    var contact = ResolvePendingRecipient(original);
                    if (contact is not null)
                    {
                        await batch.FlushAsync().ConfigureAwait(false);
                        retriedDelivery = true;
                        await DeliverHaEnvelopeCoreAsync(contact, original.EnvelopeId, cancellationToken, retry: true).ConfigureAwait(false);
                    }
                }
            }
            cancellationToken.ThrowIfCancellationRequested();
            // Keep the last durable multi-page cursor dormant while all
            // eligible records fit. Every changed proof still commits here.
            if (requiresCursor && _state.HaDeliveryPollCursor != pending[^1].EnvelopeId)
            {
                batch.Capture();
                _state.HaDeliveryPollCursor = pending[^1].EnvelopeId;
                await batch.FlushAsync().ConfigureAwait(false);
                Timing("poll_cursor_saved");
            }
            else if (!requiresCursor && !batch.HasChanges && !retriedDelivery)
                Timing("poll_single_unchanged");
        }
        RaiseStateChanged();
        if (resultFailure is not null) throw new IOException("部分接收结果提交失败，已保留原签名结果供重试。", resultFailure);
        if (allowSendYield && !continuing && fetched > ResultBatchSize && resultsSent >= ResultBatchSize &&
            _state.HaMailboxCursor is null && _state.MultiDeviceAccount is not null)
            _receiptContinuation = (identity.KeyId, Environment.TickCount64);
        return new(fetched, imported, duplicates, resultsSent, deliveredUpdated, quarantined);
    }

    private void StageRejectedHaResultCore(HaEnvelopeBinding binding, string reason)
    {
        var prior = _state.RecipientResultOutbox.FirstOrDefault(item => item.SenderKeyId == binding.SenderKeyId &&
            item.RecipientKeyId == binding.RecipientKeyId && item.EnvelopeId == binding.EnvelopeId);
        if (prior?.Outcome is HaDeliveryState.Delivered or HaDeliveryState.Rejected) return;
        if (prior is not null && prior.EnvelopeSha256 != binding.EnvelopeSha256) throw new CryptographicException("拒绝结果的信封内容冲突。");
        if (prior is not null) _state.RecipientResultOutbox.Remove(prior);
        _state.RecipientResultOutbox.Add(new(binding.SenderKeyId, binding.RecipientKeyId, binding.EnvelopeId,
            binding.EnvelopeSha256, HaDeliveryState.Rejected, reason, DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(),
            Guid.NewGuid().ToString("N"), prior is null ? "1" : (HaSequence.Parse(prior.ResultSequence) + 1).ToString(CultureInfo.InvariantCulture), BusinessApplied: false));
    }

    private ulong _publishedDeviceVersion;
    private async Task RegisterHaRouteCoreAsync(CancellationToken cancellationToken)
    {
        var ticket = _p2p.Status?.Ticket ?? _state.CurrentP2pTicket ?? "";
        var rosterVersion = HasMultiDeviceAccount
            ? Wire(RequireMultiDeviceAccount().OwnRosterJson).GetProperty("roster_version").GetUInt64() : 1UL;
        if (_publishedDeviceVersion == rosterVersion && _haRegisteredRouteTicket == ticket &&
            _haRegisteredRouteRenewAfterUnixMs > DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()) return;
        var identity = RequireIdentity();
        var server = RequireHaServerCore();
        var update = _native.CreateDeviceEndpointUpdate(identity.IdentityJson, _state.DeviceId, ticket, Guid.NewGuid().ToString("N"), rosterVersion);
        var replicated = false;
        async Task Register(string version)
        {
            var response = await server.SendAsync("v2/devices/register", "register_route", new
            {
            owner_contact = EnvelopeHaProtocol.Element(_native.ContactFromIdentity(identity.IdentityJson)),
            endpoint = EnvelopeHaProtocol.Element(update.EndpointJson), expected_version = version,
            }, identity.IdentityJson, identity.KeyId, Guid.NewGuid().ToString("N"), cancellationToken).ConfigureAwait(false);
            var reply = EnvelopeHaProtocol.Element(response);
            if (reply.GetProperty("protocol_version").GetInt32() != 2) throw new InvalidDataException("路由登记版本无效。");
            if (reply.GetProperty("status").GetString() == "replicated")
            {
                VerifyHaMutationResponse(response);
                replicated = true;
            }
            else if (reply.GetProperty("status").GetString() != "staged_single" ||
                !reply.TryGetProperty("guard_revision", out var guard) || guard.ValueKind != JsonValueKind.String ||
                HaSequence.Parse(guard.GetString()!) <= 0)
                throw new InvalidDataException("路由未获得有效登记结果。");
        }
        try { await Register("0").ConfigureAwait(false); }
        catch (EnvelopeHaServerException error) when (error.Code == "OBJECT_VERSION_CONFLICT")
        {
            var lookup = EnvelopeHaProtocol.Element(await server.SendAsync($"v2/routes/{Uri.EscapeDataString(identity.KeyId)}/{Uri.EscapeDataString(_state.DeviceId)}",
                "lookup_route", new { owner_key_id = identity.KeyId, device_id = _state.DeviceId }, identity.IdentityJson,
                identity.KeyId, Guid.NewGuid().ToString("N"), cancellationToken).ConfigureAwait(false));
            await Register(lookup.GetProperty("object_version").GetString()!).ConfigureAwait(false);
        }
        _publishedDeviceVersion = rosterVersion;
        _haRegisteredRouteTicket = ticket;
        // A staged route only establishes current-leader authentication; retry
        // it soon and never present it as replicated storage or delivery proof.
        _haRegisteredRouteRenewAfterUnixMs = replicated
            ? EnvelopeHaProtocol.Element(update.EndpointJson).GetProperty("expires_at_unix_ms").GetInt64() - 60_000
            : DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() + 30_000;
    }

    private void StageRecipientResultCore(string sender, string recipient, string envelopeId,
        string opaque, ChatMessageRecord message, string? mime)
    {
        var filePart = mime is FileManifestMime or FileChunkMime;
        var outcome = filePart && message.IsHidden ? HaDeliveryState.Deferred : HaDeliveryState.Delivered;
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var priorDescriptor = _state.RecipientResultOutbox.FirstOrDefault(item => item.SenderKeyId == sender &&
            item.RecipientKeyId == recipient && item.EnvelopeId == envelopeId);
        _state.RecipientResultOutbox.RemoveAll(item => item.SenderKeyId == sender && item.RecipientKeyId == recipient && item.EnvelopeId == envelopeId);
        _state.RecipientResultOutbox.Add(new(sender, recipient, envelopeId, HaOutboundState.Hash(opaque),
            outcome, outcome == HaDeliveryState.Deferred ? "FILE_INCOMPLETE" : "", now,
            Guid.NewGuid().ToString("N"), priorDescriptor is null ? "1" :
                (HaSequence.Parse(priorDescriptor.ResultSequence) + 1).ToString(CultureInfo.InvariantCulture), LogicalMessageId: message.LogicalMessageId));
        if (filePart && outcome == HaDeliveryState.Delivered && message.LogicalMessageId is not null)
        {
            for (var index = 0; index < _state.RecipientResultOutbox.Count; index++)
            {
                var prior = _state.RecipientResultOutbox[index];
                if (prior.SenderKeyId != sender || prior.RecipientKeyId != recipient ||
                    prior.LogicalMessageId != message.LogicalMessageId || prior.Outcome != HaDeliveryState.Deferred)
                    continue;
                _state.RecipientResultOutbox[index] = prior with
                {
                    Outcome = HaDeliveryState.Delivered, ReasonCode = "", ReceivedAtUnixMs = now,
                    ResultId = Guid.NewGuid().ToString("N"),
                    ResultSequence = (HaSequence.Parse(prior.ResultSequence) + 1).ToString(CultureInfo.InvariantCulture),
                    // This is a new result. The deferred receipt's retry delay
                    // must not postpone the first submission of the final one.
                    SignedResultJson = null, Replicated = false, LastSentAtUnixMs = null,
                };
            }
        }
    }

    private string SignDurableResult(string identityJson, HaRecipientResultDescriptor descriptor)
    {
        var result = new HaRecipientResult(2, descriptor.SenderKeyId, descriptor.RecipientKeyId,
            descriptor.EnvelopeId, descriptor.EnvelopeSha256, descriptor.Outcome.ToString().ToLowerInvariant(),
            descriptor.ReasonCode ?? "", EnvelopeHaProtocol.Decimal(descriptor.ReceivedAtUnixMs),
            descriptor.ResultId, descriptor.ResultSequence, "");
        return new EnvelopeHaProtocol(_native).SignResult(identityJson, result);
    }

    // Only called under the engine gate, after business state and all result
    // descriptors are durable. No network request occurs while preparing this
    // batch. Each /results reply still has its own durable commit before the
    // next upload. The original result IDs, ordering and retry deadlines stand.
    private async Task<bool> PersistResultSignaturesAsync(HaRecipientResultDescriptor[] due, int start,
        Func<bool> shouldYield, CancellationToken token)
    {
        var identity = RequireIdentity();
        var outbox = _state.RecipientResultOutbox;
        var changes = new List<(int Position, int Index, HaRecipientResultDescriptor Signed)>();
        var end = Math.Min(due.Length, start + ResultBatchSize);
        for (var i = start; i < end; i++)
        {
            token.ThrowIfCancellationRequested();
            if (shouldYield()) return false;
            var row = due[i];
            if (row.SignedResultJson is not null) continue;
            var index = outbox.IndexOf(row);
            if (index < 0 || row.Replicated || row.RecipientKeyId != identity.KeyId ||
                changes.Any(change => change.Index == index))
                throw new InvalidDataException("待签收结果与已保存的记录不匹配。");
            var signed = SignDurableResult(identity.IdentityJson, row);
            changes.Add((i, index, row with { SignedResultJson = signed }));
        }
        token.ThrowIfCancellationRequested();
        if (shouldYield()) return false;
        if (changes.Any(change => outbox[change.Index] != due[change.Position]))
            throw new InvalidDataException("签收期间待提交的记录发生变更。");
        foreach (var change in changes) outbox[change.Index] = change.Signed;
        try { await PersistCoreAsync(token).ConfigureAwait(false); }
        catch
        {
            foreach (var change in changes) outbox[change.Index] = due[change.Position];
            throw;
        }
        foreach (var change in changes) due[change.Position] = change.Signed;
        Timing("result_signatures_saved");
        return true;
    }

    // Called only after the business state and descriptor have been persisted.
    // A signing or second-save failure leaves the descriptor available for retry.
    private async Task<string?> SignRecipientResultCoreAsync(string envelopeId, CancellationToken cancellationToken, string? senderKeyId = null)
    {
        var identity = RequireIdentity();
        var index = _state.RecipientResultOutbox.FindIndex(item =>
            item.RecipientKeyId == identity.KeyId && item.EnvelopeId == envelopeId &&
            (senderKeyId is null || item.SenderKeyId == senderKeyId));
        if (index < 0) return null; // Legacy locally stored message; do not invent historical proof.
        var descriptor = _state.RecipientResultOutbox[index];
        if (descriptor.SignedResultJson is not null) return descriptor.SignedResultJson;
        var signed = SignDurableResult(identity.IdentityJson, descriptor);
        _state.RecipientResultOutbox[index] = descriptor with { SignedResultJson = signed };
        try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
        catch { _state.RecipientResultOutbox[index] = descriptor; throw; }
        return signed;
    }

    private Task<bool> ApplyRecipientResultCoreAsync(string envelopeId, string resultJson,
        string contactJson, CancellationToken cancellationToken) =>
        UpdateRecipientResultCoreAsync(envelopeId, resultJson, contactJson, null, cancellationToken);

    private async Task<bool> UpdateRecipientResultCoreAsync(string envelopeId, string resultJson,
        string contactJson, DeliveryStatusBatch? batch, CancellationToken cancellationToken)
    {
        var index = _state.PendingEnvelopes.FindIndex(item => item.EnvelopeId == envelopeId);
        if (index < 0 || _state.PendingEnvelopes[index].Ha is null) return false;
        var pending = _state.PendingEnvelopes[index];
        var ha = pending.Ha!;
        var result = new EnvelopeHaProtocol(_native).VerifyResult(resultJson, contactJson, EnvelopeHaProtocol.Binding(pending));
        var next = result.Outcome switch
        {
            "delivered" => HaDeliveryState.Delivered,
            "rejected" => HaDeliveryState.Rejected,
            "deferred" => HaDeliveryState.Deferred,
            _ => throw new InvalidDataException("未知收件结果。"),
        };
        if (ha.RecipientResultJson is { } priorJson)
        {
            var prior = EnvelopeHaProtocol.Deserialize<HaRecipientResult>(priorJson);
            if (result.ResultId == prior.ResultId && result != prior)
                throw new InvalidDataException("相同结果 ID 不允许替换内容或序号。");
            var order = HaSequence.Parse(result.ResultSequence).CompareTo(HaSequence.Parse(prior.ResultSequence));
            if (order < 0) return ha.DeliveryState is HaDeliveryState.Delivered or HaDeliveryState.Rejected;
            if (order == 0)
            {
                if (result != prior) throw new InvalidDataException("同一结果序号发生内容冲突。");
                return ha.DeliveryState is HaDeliveryState.Delivered or HaDeliveryState.Rejected;
            }
            if (ha.DeliveryState is HaDeliveryState.Delivered or HaDeliveryState.Rejected)
                throw new InvalidDataException("收件终态不能被后续结果替换。");
        }
        // A single status reply can contain both an expiry receipt and the
        // last nonterminal observation. Verify that observation above, then
        // preserve expiry without interrupting polling of unrelated messages.
        if (ha.DeliveryState == HaDeliveryState.Expired && next == HaDeliveryState.Deferred) return false;
        if (ha.DeliveryState == HaDeliveryState.Expired &&
            (next != HaDeliveryState.Delivered || HaSequence.Parse(result.ReceivedAt) >= ha.NotAfterUnixMs))
            throw new InvalidDataException("到期后的结果不允许改写正式到期状态。");
        var messagesBefore = _state.Messages.ToArray();
        batch?.Capture();
        try
        {
            _state.PendingEnvelopes[index] = pending with
            {
                Ha = ha with { DeliveryState = next, RecipientResultJson = resultJson },
                DeliveryState = next == HaDeliveryState.Delivered ? DeliveryState.Delivered :
                    next == HaDeliveryState.Rejected ? DeliveryState.Failed : pending.DeliveryState,
                LastError = next == HaDeliveryState.Rejected ? result.ReasonCode : null,
                EnvelopeBase64 = next is HaDeliveryState.Delivered or HaDeliveryState.Rejected ? string.Empty : pending.EnvelopeBase64,
            };
            RefreshLogicalMessageDeliveryCore(pending.LogicalMessageId ?? envelopeId);
            var children = _state.PendingEnvelopes.Where(item =>
                (item.LogicalMessageId ?? item.EnvelopeId) == (pending.LogicalMessageId ?? envelopeId)).ToArray();
            if (pending.RecipientAccountKeyId is null && children.Length > 0 &&
                children.Select(item => item.ChildIndex).Distinct().Count() == children.Max(item => item.ChildCount) &&
                children.All(item => item.Ha is { DeliveryState: HaDeliveryState.Delivered, RecipientResultJson: not null }))
            {
                for (var messageIndex = 0; messageIndex < _state.Messages.Count; messageIndex++)
                {
                    var message = _state.Messages[messageIndex];
                    if ((message.LogicalMessageId ?? message.EnvelopeId) == (pending.LogicalMessageId ?? envelopeId))
                        _state.Messages[messageIndex] = message with
                        {
                            VerifiedRecipientResultJson = JsonSerializer.Serialize(children.Select(item => item.Ha!.RecipientResultJson)),
                        };
                }
            }
            if (batch is null) await PersistCoreAsync(cancellationToken).ConfigureAwait(false);
        }
        catch
        {
            _state.PendingEnvelopes[index] = pending;
            _state.Messages.Clear(); _state.Messages.AddRange(messagesBefore);
            throw;
        }
        return next is HaDeliveryState.Delivered or HaDeliveryState.Rejected;
    }
}
