using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Models;
using Envelope.Windows.Core.Networking;

namespace Envelope.Windows.Core.Application;

public sealed partial class EnvelopeClientEngine
{
    // A synthetic roster provider has no live signed route directory.
    private bool HasDeviceRoutes => UsesHaRelay &&
        (DeviceRosterLookupForVerification is null || DeviceRouteLoopbackPortForVerification is not null);
    private readonly Dictionary<string, System.Text.Json.JsonElement> _deviceRoutes = new();
    internal void RememberDeviceEndpoint(string key, System.Text.Json.JsonElement endpoint)
    {
        if (_deviceRoutes.Count >= 128) _deviceRoutes.Remove(_deviceRoutes.Keys.First());
        _deviceRoutes[key] = endpoint.Clone();
    }

    private static bool IsPrivateDeviceAddress(string address)
    {
        if (!System.Net.IPAddress.TryParse(address, out var ip) || ip.ToString() != address) return false;
        return ip.GetAddressBytes() is [10, _, _, _] or [172, >= 16 and <= 31, _, _] or [192, 168, _, _];
    }
    internal int? DeviceRouteLoopbackPortForVerification { get; set; }

    // A receipt can settle this exact child while discovery is in progress.
    // Do not resubmit, downgrade it to pending or infer success from another
    // child. Only a terminal persisted signature for the original counts.
    private DeliveryResult? RecheckDeviceRouteCore(PendingEnvelopeRecord original, StoredContact contact)
    {
        var current = _state.PendingEnvelopes.SingleOrDefault(p => p.EnvelopeId == original.EnvelopeId);
        if (current == original) return null;
        if (current?.Ha is { RecipientResultJson: { } result } ha && current.DevicePair == original.DevicePair &&
            current.RecipientAccountKeyId == original.RecipientAccountKeyId &&
            current.LogicalMessageId == original.LogicalMessageId &&
            EnvelopeHaProtocol.Binding(current) == EnvelopeHaProtocol.Binding(original))
        {
            var signed = new EnvelopeHaProtocol(_native).VerifyResult(result, contact.ContactJson,
                EnvelopeHaProtocol.Binding(original));
            if (HaSequence.Parse(signed.ReceivedAt) < ha.NotAfterUnixMs &&
                (signed.Outcome, ha.DeliveryState, current.DeliveryState) is
                    ("delivered", HaDeliveryState.Delivered, DeliveryState.Delivered) or
                    ("rejected", HaDeliveryState.Rejected, DeliveryState.Failed))
                return new("device_already_settled", current.DeliveryState, "原信封已收到有效签名结果。");
        }
        return new("local", DeliveryState.Pending, "原信封状态已变更，暂停本次发送等待对账。");
    }

    private async Task<DeliveryResult?> TryDeviceRouteCoreAsync(PendingEnvelopeRecord pending,
        StoredContact contact, ulong rosterVersion, int? port, CancellationToken cancellationToken)
    {
        var pair = pending.DevicePair!;
        var identity = RequireIdentity();
        var ha = pending.Ha!;
        string? attempted = null;
        if (_deviceRoutes.Remove(contact.KeyId, out var cached))
        {
            if (await Attempt(cached) is { } result) return result;
            if (RecheckDeviceRouteCore(pending, contact) is { } settled) return settled;
        }
        try
        {
            var response = EnvelopeHaProtocol.Element(await SendHaAuthorizedCoreAsync(
                "v2/routes/lookup", "lookup_route",
                new { owner_key_id = pending.RecipientKeyId, device_id = pair.RecipientDeviceId },
                identity.IdentityJson, identity.KeyId, Guid.NewGuid().ToString("N"), cancellationToken)
                .ConfigureAwait(false));
            var raw = response.GetProperty("endpoint");
            return await Attempt(raw);
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }
        catch (Exception) { return null; }

        async Task<DeliveryResult?> Attempt(System.Text.Json.JsonElement raw)
        {
            try
            {
                if (raw.ValueKind == System.Text.Json.JsonValueKind.Null) return null;
                // Use the value returned by the native verifier, never a second
                // untrusted projection from discovery or a saved root contact.
                var verified = _native.HaV2(EnvelopeHaProtocol.Serialize(new
                {
                    op = "verify_device_endpoint", contact = Wire(contact.ContactJson), endpoint = raw,
                }));
                var endpoint = EnvelopeHaProtocol.Deserialize<DeviceEndpointUpdateDto>(verified.GetRawText());
                if (endpoint.DeviceId != pair.RecipientDeviceId || endpoint.OwnerIdentityKeyId != pending.RecipientKeyId ||
                    endpoint.DeviceListVersion <= 0 || (ulong)endpoint.DeviceListVersion != rosterVersion) return null;
                var ticket = EnvelopeP2pTicket.Parse(endpoint.P2pTicket);
                if (ticket.DeviceId != pair.RecipientDeviceId || ticket.Port < 1024 ||
                    (port is not null ? ticket.Addresses is not ["127.0.0.1"] || ticket.Port != port
                        : ticket.Addresses.Count > 8 || !ticket.Addresses.All(IsPrivateDeviceAddress)) ||
                    attempted == endpoint.P2pTicket || ticket.CreatedAtUnixMs <= 0 || ticket.ExpiresAtUnixMs <= ticket.CreatedAtUnixMs ||
                    ticket.ExpiresAtUnixMs - ticket.CreatedAtUnixMs > EnvelopeP2pTransport.DefaultTicketTtl.TotalMilliseconds ||
                    !_p2pCooldown.CanAttempt(contact.KeyId, endpoint.P2pTicket)) return null;
                if (await ValidateRetryDeviceCoreAsync(pending, contact, cancellationToken).ConfigureAwait(false)
                    != rosterVersion) return null;
                if (RecheckDeviceRouteCore(pending, contact) is { } settled) return settled;
                var now = MultiDeviceNow;
                var deadline = Math.Min(ha.NotAfterUnixMs, Math.Min(endpoint.ExpiresAtUnixMs, ticket.ExpiresAtUnixMs));
                if (deadline <= now || ticket.CreatedAtUnixMs > now + 60_000 || endpoint.CreatedAtUnixMs > now + 60_000)
                    return null;
                using var bounded = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
                bounded.CancelAfter(TimeSpan.FromMilliseconds(Math.Min(deadline - now,
                    EnvelopeP2pTransport.FastAttemptTimeout.TotalMilliseconds)));
                attempted = endpoint.P2pTicket;
                var ack = await _p2p.SendEnvelopeAsync(attempted, DecodeBase64Url(pending.EnvelopeBase64),
                    pending.EnvelopeId, cancellationToken: bounded.Token).ConfigureAwait(false);
                if (ack.IsOk && ack.EnvelopeId == pending.EnvelopeId && ack.RecipientResultsJson is not { Count: > 0 } &&
                    ack.RecipientResultJson is { } result &&
                    HaSequence.Parse(EnvelopeHaProtocol.Deserialize<HaRecipientResult>(result).ReceivedAt) < ha.NotAfterUnixMs &&
                    await ApplyRecipientResultCoreAsync(pending.EnvelopeId, result, contact.ContactJson, cancellationToken)
                        .ConfigureAwait(false))
                {
                    RememberDeviceEndpoint(contact.KeyId, raw);
                    _p2pCooldown.RecordSuccess(contact.KeyId, attempted);
                    return new("device_route_p2p_v2", _state.PendingEnvelopes.Single(
                        item => item.EnvelopeId == pending.EnvelopeId).DeliveryState, "设备签收结果已经验签并保存。");
                }
            }
            catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }
            catch (Exception)
            {
                // Discovery and transport are optional. The caller revalidates
                // authorization before submitting the original sealed child.
            }
            if (attempted is not null) _p2pCooldown.RecordFailure(contact.KeyId, attempted);
            return null;
        }
    }
}
