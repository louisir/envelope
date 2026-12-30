using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Models;
using Envelope.Windows.Core.Networking;

namespace Envelope.Windows.Core.Application;

public sealed partial class EnvelopeClientEngine
{
    // Injected only by the verification assembly; all production calls use the
    // authenticated HA relay and retain the same crypto/state transaction paths.
    internal Func<string, bool, CancellationToken, Task<JsonElement>>? DeviceRosterLookupForVerification { get; set; }
    internal Func<JsonElement, string, string, CancellationToken, Task<JsonElement>>? DeviceRosterPublishForVerification { get; set; }
    internal Func<PendingEnvelopeRecord, CancellationToken, Task<DeliveryResult>>? DeviceEnvelopeDeliveryForVerification { get; set; }
    internal Action<string>? DeviceSendPhaseForVerification { get; set; }
    internal Action<ReadSyncObservation>? ReadSyncForVerification { get; set; }

    private static ReadSyncObservation ReadObservationCore(string type, string envelopeId, JsonElement evt)
    {
        var ids = evt.GetProperty("payload").GetProperty("read_ids").EnumerateArray()
            .Select(id => id.GetString()!).Order(StringComparer.Ordinal).ToArray();
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(string.Join("\n", ids)));
        return new(type, envelopeId, evt.GetProperty("logical_message_id").GetString()!, ids.Length,
            Convert.ToHexString(digest).ToLowerInvariant());
    }

    private void ReportReadSyncCore(ReadSyncObservation observation)
    {
        try { ReadSyncForVerification?.Invoke(observation); }
        catch (Exception) { /* Missing evidence invalidates the test, never a committed delivery. */ }
    }
    public bool HasMultiDeviceAccount => _state.MultiDeviceAccount is not null;
    private const string DeviceLinkKind = "envelope.device-link";
    private const long DeviceLifetimeMs = 365L * 24 * 60 * 60 * 1000;

    private JsonElement MultiDeviceCommand(object request) => _native.MultiDevice(JsonSerializer.Serialize(request, Json));
    private static long MultiDeviceNow => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
    private static JsonElement Wire(string json) => EnvelopeHaProtocol.Element(json);
    private MultiDeviceAccountState RequireMultiDeviceAccount() => _state.MultiDeviceAccount ??
        throw new InvalidOperationException("请先创建多设备账户或完成设备绑定。");

    public async Task<IdentityCreationResult> CreateMultiDeviceAccountAsync(string displayName,
        CancellationToken cancellationToken = default)
    {
        EnsureInitialized();
        var phrase = _native.GenerateRecoveryPhrase();
        var root = _native.RecoverIdentity(NormalizeDisplayName(displayName), phrase);
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            if (_state.Identity is not null) throw new InvalidOperationException("请先清空本机身份，再创建新账户。");
            var device = PrepareAccountDeviceCore(root, null, "0");
            await InstallAccountDeviceCoreAsync(root, device, null, cancellationToken).ConfigureAwait(false);
        }
        finally { _gate.Release(); }
        RaiseStateChanged();
        return new(root, phrase);
    }

    public async Task<IdentityCreationResult> RestoreMultiDeviceAccountAsync(string displayName, string recoveryPhrase,
        bool replaceExisting, CancellationToken cancellationToken = default)
    {
        EnsureInitialized();
        var phrase = RecoveryPhrase.Parse(recoveryPhrase);
        var root = _native.RecoverIdentity(NormalizeDisplayName(displayName), phrase);
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            if (_state.Identity is not null && !replaceExisting)
                throw new InvalidOperationException("恢复将替换当前身份和本地记录，必须明确确认。");
            await RestoreAccountDeviceCoreAsync(root, cancellationToken).ConfigureAwait(false);
        }
        finally { _gate.Release(); }
        RaiseStateChanged();
        return new(root, phrase);
    }

    private async Task RestoreAccountDeviceCoreAsync(IdentitySummary root, CancellationToken cancellationToken)
    {
        JsonElement? existing = null;
        var version = "0";
        try
        {
            var reply = DeviceRosterLookupForVerification is { } lookup
                ? await lookup(root.KeyId, false, cancellationToken).ConfigureAwait(false)
                : Wire(await RequireHaServerCore().SendAsync("v2/accounts/devices/lookup", "lookup_device_roster", new { owner_key_id = root.KeyId },
                    root.IdentityJson, root.KeyId, Guid.NewGuid().ToString("N"), cancellationToken).ConfigureAwait(false));
            existing = reply.GetProperty("roster");
            version = reply.GetProperty("object_version").GetString()!;
            // Verify the historical snapshot at issuance, including signatures
            // over non-ASCII names. Only unexpired grants enter the new roster.
            var issued = existing.Value.GetProperty("issued_at_unix_ms").GetInt64();
            if (issued > MultiDeviceNow + 300_000) throw new CryptographicException("恢复名单签发时间异常。");
            MultiDeviceCommand(new { op = "verify_roster", roster = existing.Value, expected_root_contact = Wire(root.ContactJson),
                min_roster_version = 1, now_unix_ms = issued });
        }
        catch (EnvelopeHaServerException error) when (error.Code == "AUTH_FAILED" &&
            error.Reason is "NOT_REGISTERED" or "DEVICE_ROSTER_NOT_FOUND") { }
        var pending = _state.PendingAccountRecovery;
        if (pending?.AccountKeyId == root.KeyId && existing is { } directory &&
            directory.GetProperty("devices").EnumerateArray().Any(item =>
                item.GetProperty("device_contact").GetProperty("key_id").GetString() == pending.Device.KeyId))
        {
            var proposed = Wire(pending.RosterJson);
            var proposedVersion = proposed.GetProperty("roster_version").GetUInt64();
            MultiDeviceCommand(new { op = "verify_roster", roster = directory, expected_root_contact = Wire(root.ContactJson),
                min_roster_version = proposedVersion, now_unix_ms = MultiDeviceNow });
            if (directory.GetProperty("roster_version").GetUInt64() == proposedVersion && !JsonElementDeepEquals(directory, proposed) ||
                !JsonElementDeepEquals(DeviceCertificateForKey(directory, pending.Device.KeyId), DeviceCertificateForKey(proposed, pending.Device.KeyId)))
                throw new CryptographicException("已提交的恢复名单与本机恢复请求发生冲突。");
            await InstallAccountDeviceCoreAsync(root, pending with { RosterJson = directory.GetRawText() }, version, cancellationToken)
                .ConfigureAwait(false);
            return;
        }
        if (pending?.AccountKeyId != root.KeyId || pending.ExpectedVersion != version)
        {
            var previous = pending;
            pending = PrepareAccountDeviceCore(root, existing, version);
            _state.PendingAccountRecovery = pending;
            try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
            catch { _state.PendingAccountRecovery = previous; throw; }
        }
        var publishedVersion = await SubmitAccountRosterCoreAsync(pending.RosterJson, pending.ExpectedVersion,
            pending.OperationId, root.IdentityJson, root.KeyId, cancellationToken).ConfigureAwait(false);
        await InstallAccountDeviceCoreAsync(root, pending, publishedVersion, cancellationToken).ConfigureAwait(false);
    }

    private PendingAccountRecovery PrepareAccountDeviceCore(IdentitySummary root, JsonElement? existingRoster, string expectedVersion)
    {
        var deviceId = Guid.NewGuid().ToString("N");
        var now = MultiDeviceNow;
        var generated = MultiDeviceCommand(new { op = "generate_device", display_name = "Windows", device_id = deviceId,
            generation = 1, now_unix_ms = now, pairing_ttl_seconds = 600 });
        var request = generated.GetProperty("pairing_request");
        var certificate = MultiDeviceCommand(new { op = "authorize_device", root_identity_json = root.IdentityJson,
            pairing_request = request, confirmed_challenge = request.GetProperty("challenge").GetString(),
            now_unix_ms = now, certificate_expires_at_unix_ms = checked(now + DeviceLifetimeMs) }).GetProperty("certificate");
        var active = existingRoster?.GetProperty("devices").EnumerateArray().Where(item => item.GetProperty("expires_at_unix_ms").GetInt64() > now).ToArray() ?? [];
        var expired = existingRoster?.GetProperty("devices").EnumerateArray().Where(item => item.GetProperty("expires_at_unix_ms").GetInt64() <= now)
            .Select(item => item.GetProperty("device_id").GetString()!).ToArray() ?? [];
        var revoked = (existingRoster?.GetProperty("revoked_device_ids").EnumerateArray().Select(item => item.GetString()!) ?? [])
            .Concat(expired).Distinct(StringComparer.Ordinal).ToArray();
        var roster = MultiDeviceCommand(new { op = "create_roster", root_identity_json = root.IdentityJson,
            roster_version = checked((existingRoster?.GetProperty("roster_version").GetUInt64() ?? 0) + 1),
            devices = active.Append(certificate).ToArray(), revoked_device_ids = revoked,
            now_unix_ms = now, roster_expires_at_unix_ms = checked(now + DeviceLifetimeMs) }).GetProperty("roster");
        var contact = generated.GetProperty("device_contact");
        var device = new SecureIdentityRecord(generated.GetProperty("identity_json").GetString()!, contact.GetProperty("key_id").GetString()!,
            root.DisplayName, now);
        return new(root.KeyId, deviceId, device, roster.GetRawText(), expectedVersion, Guid.NewGuid().ToString("N"));
    }

    private async Task InstallAccountDeviceCoreAsync(IdentitySummary root, PendingAccountRecovery device,
        string? publishedVersion, CancellationToken cancellationToken)
    {
        void Install(WindowsClientState state)
        {
            state.Identity = device.Device with { DisplayName = root.DisplayName };
            state.DeviceId = device.DeviceId;
            state.PendingDeviceLink = null;
            state.PendingAccountRecovery = null;
            state.MultiDeviceAccount = new()
            {
                AccountContactJson = root.ContactJson, AccountKeyId = root.KeyId, AccountDisplayName = root.DisplayName,
                RootIdentityJson = root.IdentityJson, OwnRosterJson = device.RosterJson,
                RosterPublicationOperationId = publishedVersion is null ? device.OperationId : null,
                OwnRosterObjectVersion = publishedVersion ?? device.ExpectedVersion,
                RosterPublished = publishedVersion is not null,
            };
            state.MultiDeviceAccount.RosterVersions[root.KeyId] = Wire(device.RosterJson).GetProperty("roster_version").GetUInt64();
        }
        if (_state.Identity is not null)
        {
            await _p2p.StopAsync().ConfigureAwait(false);
            await ResetIdentityCoreAsync(Install, cancellationToken).ConfigureAwait(false);
        }
        else
        {
            var before = CloneClientStateCore(_state);
            Install(_state);
            try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
            catch { _state = before; throw; }
        }
    }

    public async Task<string> CreateDeviceLinkRequestAsync(CancellationToken cancellationToken = default)
    {
        EnsureInitialized();
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            if (_state.Identity is not null) throw new InvalidOperationException("本机已有账户；请先清空本机身份再绑定。");
            var deviceId = Guid.NewGuid().ToString("N");
            var generated = MultiDeviceCommand(new { op = "generate_device", display_name = "Windows", device_id = deviceId,
                generation = 1, now_unix_ms = MultiDeviceNow, pairing_ttl_seconds = 600 });
            var pending = new PendingDeviceLinkState(generated.GetProperty("identity_json").GetString()!,
                generated.GetProperty("pairing_request").GetRawText(), deviceId);
            var before = _state.PendingDeviceLink;
            _state.PendingDeviceLink = pending;
            try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
            catch { _state.PendingDeviceLink = before; throw; }
            return pending.DeviceRequestJson;
        }
        finally { _gate.Release(); }
    }

    public async Task<string> ApproveDeviceLinkAsync(string pairingRequestJson, string confirmedChallenge,
        CancellationToken cancellationToken = default)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            var account = RequireMultiDeviceAccount();
            if (account.RootIdentityJson is null) throw new InvalidOperationException("请在保存账户恢复凭据的设备上批准绑定。");
            await EnsureMultiDeviceRosterCoreAsync(cancellationToken).ConfigureAwait(false);
            var now = MultiDeviceNow;
            var request = Wire(pairingRequestJson);
            if (request.GetProperty("challenge").GetString() != confirmedChallenge) throw new CryptographicException("绑定 challenge 未确认。");
            var oldRoster = Wire(account.OwnRosterJson);
            var certificate = oldRoster.GetProperty("devices").EnumerateArray().SingleOrDefault(item =>
                item.GetProperty("device_id").GetString() == request.GetProperty("device_id").GetString());
            var roster = oldRoster;
            var authorized = MultiDeviceCommand(new { op = "authorize_device", root_identity_json = account.RootIdentityJson,
                pairing_request = request, confirmed_challenge = confirmedChallenge, now_unix_ms = now,
                certificate_expires_at_unix_ms = checked(now + DeviceLifetimeMs) }).GetProperty("certificate");
            if (certificate.ValueKind == JsonValueKind.Object)
            {
                if (certificate.GetProperty("pairing_challenge").GetString() != confirmedChallenge ||
                    certificate.GetProperty("generation").GetUInt64() != request.GetProperty("generation").GetUInt64() ||
                    (certificate.TryGetProperty("pairing_proof", out var proof) &&
                     !JsonElementDeepEquals(proof, authorized.GetProperty("pairing_proof"))) ||
                    !JsonElementDeepEquals(certificate.GetProperty("device_contact"), request.GetProperty("device_contact")))
                    throw new CryptographicException("已批准设备与绑定请求发生冲突。");
            }
            else
            {
                certificate = authorized;
                var devices = oldRoster.GetProperty("devices").EnumerateArray().Append(certificate).ToArray();
                roster = MultiDeviceCommand(new { op = "create_roster", root_identity_json = account.RootIdentityJson,
                    roster_version = checked(oldRoster.GetProperty("roster_version").GetUInt64() + 1), devices,
                    revoked_device_ids = oldRoster.GetProperty("revoked_device_ids"), now_unix_ms = now,
                    roster_expires_at_unix_ms = checked(now + DeviceLifetimeMs) }).GetProperty("roster");
                var previous = CloneClientStateCore(_state);
                account.OwnRosterJson = roster.GetRawText();
                account.RosterPublished = false;
                account.RosterPublicationOperationId = Guid.NewGuid().ToString("N");
                account.RosterVersions[account.AccountKeyId] = roster.GetProperty("roster_version").GetUInt64();
                try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
                catch { _state = previous; throw; }
            }
            await PublishMultiDeviceRosterCoreAsync(cancellationToken).ConfigureAwait(false);
            var snapshot = ContactSyncEventCore();
            var counter = await ReserveMessageCounterCoreAsync(cancellationToken).ConfigureAwait(false);
            var sealedSnapshot = SealMultiDeviceCore(snapshot, OwnDeviceCertificateCore(), roster, certificate, roster, counter);
            return JsonSerializer.Serialize(new { version = 1, kind = DeviceLinkKind, pairing_request = request,
                certificate, roster, contacts_envelope_b64 = sealedSnapshot.GetProperty("envelope_b64").GetString(),
                contacts_sender_key_id = RequireIdentity().KeyId }, Json);
        }
        finally { _gate.Release(); }
    }

    public async Task CompleteDeviceLinkAsync(string completionJson, CancellationToken cancellationToken = default)
    {
        EnsureInitialized();
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            if (_state.Identity is not null) throw new InvalidOperationException("本机已有账户；请先清空本机身份再绑定。");
            var pending = _state.PendingDeviceLink ?? throw new InvalidOperationException("请先在本机生成绑定请求。");
            var completion = Wire(completionJson);
            if (completion.GetProperty("version").GetInt32() != 1 || completion.GetProperty("kind").GetString() != DeviceLinkKind)
                throw new InvalidDataException("不是设备绑定完成包。");
            var request = Wire(pending.DeviceRequestJson);
            var certificate = completion.GetProperty("certificate");
            if (!completion.TryGetProperty("pairing_request", out var approvedRequest) || !JsonElementDeepEquals(approvedRequest, request) ||
                certificate.GetProperty("device_id").GetString() != pending.DeviceId ||
                certificate.GetProperty("generation").GetUInt64() != request.GetProperty("generation").GetUInt64() ||
                certificate.GetProperty("pairing_challenge").GetString() != request.GetProperty("challenge").GetString() ||
                !JsonElementDeepEquals(certificate.GetProperty("device_contact"), request.GetProperty("device_contact")))
                throw new CryptographicException("绑定完成包与本机请求不匹配。");
            if (!completion.TryGetProperty("contacts_envelope_b64", out var contactsEnvelope) ||
                contactsEnvelope.ValueKind != JsonValueKind.String || string.IsNullOrWhiteSpace(contactsEnvelope.GetString()) ||
                !completion.TryGetProperty("contacts_sender_key_id", out var sender) ||
                sender.ValueKind != JsonValueKind.String || string.IsNullOrWhiteSpace(sender.GetString()))
                throw new InvalidDataException("绑定完成包缺少联系人快照或发送设备。");
            var rootContact = certificate.GetProperty("root_contact");
            var roster = completion.GetProperty("roster");
            MultiDeviceCommand(new { op = "verify_certificate", certificate, expected_root_contact = rootContact, now_unix_ms = MultiDeviceNow });
            MultiDeviceCommand(new { op = "verify_roster", roster, expected_root_contact = rootContact, min_roster_version = 0, now_unix_ms = MultiDeviceNow });
            if (!roster.GetProperty("devices").EnumerateArray().Any(item => JsonElementDeepEquals(item, certificate)))
                throw new CryptographicException("绑定设备未在有效设备名单中。");
            var directory = DeviceRosterLookupForVerification is { } lookup
                ? await lookup(rootContact.GetProperty("key_id").GetString()!, false, cancellationToken).ConfigureAwait(false)
                : Wire(await RequireHaServerCore().SendAsync("v2/accounts/devices/lookup", "lookup_device_roster",
                    new { owner_key_id = rootContact.GetProperty("key_id").GetString() }, pending.DeviceIdentityJson,
                    certificate.GetProperty("device_contact").GetProperty("key_id").GetString()!, Guid.NewGuid().ToString("N"), cancellationToken).ConfigureAwait(false));
            var currentRoster = directory.GetProperty("roster");
            MultiDeviceCommand(new { op = "verify_roster", roster = currentRoster, expected_root_contact = rootContact,
                min_roster_version = roster.GetProperty("roster_version").GetUInt64(), now_unix_ms = MultiDeviceNow });
            if (currentRoster.GetProperty("roster_version").GetUInt64() == roster.GetProperty("roster_version").GetUInt64() &&
                !JsonElementDeepEquals(currentRoster, roster))
                throw new CryptographicException("绑定完成包与当前同版本设备名单的内容发生冲突。");
            if (!currentRoster.GetProperty("devices").EnumerateArray().Any(item => JsonElementDeepEquals(item, certificate)))
                throw new CryptographicException("绑定设备已撤销或授权发生变化。");
            roster = currentRoster;
            var before = CloneClientStateCore(_state);
            var deviceContact = certificate.GetProperty("device_contact");
            _state.Identity = new(pending.DeviceIdentityJson, deviceContact.GetProperty("key_id").GetString()!,
                rootContact.GetProperty("display_name").GetString()!, MultiDeviceNow);
            _state.DeviceId = pending.DeviceId;
            _state.MultiDeviceAccount = new()
            {
                AccountContactJson = rootContact.GetRawText(), AccountKeyId = rootContact.GetProperty("key_id").GetString()!,
                AccountDisplayName = rootContact.GetProperty("display_name").GetString()!, OwnRosterJson = roster.GetRawText(),
                RosterPublished = true,
                OwnRosterObjectVersion = directory.GetProperty("object_version").GetString()!,
            };
            _state.MultiDeviceAccount.RosterVersions[_state.MultiDeviceAccount.AccountKeyId] = roster.GetProperty("roster_version").GetUInt64();
            try
            {
                await ImportMultiDeviceEnvelopeCoreAsync(contactsEnvelope.GetString()!, sender.GetString(),
                    cancellationToken, bindingSnapshot: true).ConfigureAwait(false);
                _state.PendingDeviceLink = null;
                _state.PendingAccountRecovery = null;
                await PersistCoreAsync(cancellationToken).ConfigureAwait(false);
            }
            catch { _state = before; throw; }
        }
        finally { _gate.Release(); }
        RaiseStateChanged();
    }

    private async Task PublishMultiDeviceRosterCoreAsync(CancellationToken cancellationToken)
    {
        var account = RequireMultiDeviceAccount();
        if (account.RosterPublished) return;
        if (account.RootIdentityJson is null) throw new InvalidOperationException("本机没有批准设备所需的账户凭据。");
        if (account.RosterPublicationOperationId is null)
        {
            account.RosterPublicationOperationId = Guid.NewGuid().ToString("N");
            await PersistCoreAsync(cancellationToken).ConfigureAwait(false);
        }
        string version;
        try
        {
            version = await SubmitAccountRosterCoreAsync(account.OwnRosterJson, account.OwnRosterObjectVersion,
                account.RosterPublicationOperationId, account.RootIdentityJson, account.AccountKeyId, cancellationToken).ConfigureAwait(false);
        }
        catch (EnvelopeHaServerException error) when (error.Code == "OBJECT_VERSION_CONFLICT")
        {
            // A second management device may have committed another grant or
            // revocation. Recover the winning directory without silently merging
            // or reapplying the rejected proposal on top of it.
            var proposed = Wire(account.OwnRosterJson);
            var winner = await ReadMultiDeviceRosterCoreAsync(account.AccountKeyId, cancellationToken,
                byDevice: false, resolvePublicationConflict: true).ConfigureAwait(false);
            if (!JsonElementDeepEquals(proposed, winner))
                throw new InvalidOperationException("设备名单已由其他设备修改，请核对最新名单后重试。", error);
            return;
        }
        var oldVersion = account.OwnRosterObjectVersion;
        var oldOperationId = account.RosterPublicationOperationId;
        account.OwnRosterObjectVersion = version;
        account.RosterPublished = true;
        account.RosterPublicationOperationId = null;
        try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
        catch { account.OwnRosterObjectVersion = oldVersion; account.RosterPublished = false; account.RosterPublicationOperationId = oldOperationId; throw; }
    }

    private async Task<string> SubmitAccountRosterCoreAsync(string json, string expectedVersion, string operationId,
        string rootIdentity, string accountKeyId, CancellationToken cancellationToken)
    {
        var response = DeviceRosterPublishForVerification is { } publish
            ? await publish(Wire(json), expectedVersion, operationId, cancellationToken).ConfigureAwait(false)
            : Wire(await RequireHaServerCore().SendAsync("v2/accounts/devices", "publish_device_roster",
                new { roster = Wire(json), expected_version = expectedVersion },
                rootIdentity, accountKeyId, operationId, cancellationToken).ConfigureAwait(false));
        VerifyHaMutationResponse(response.GetRawText());
        var version = response.GetProperty("object_version").GetString()!;
        if (HaSequence.Parse(version) <= HaSequence.Parse(expectedVersion)) throw new InvalidDataException("设备名单提交版本无效。");
        return version;
    }

    private async Task EnsureMultiDeviceRosterCoreAsync(CancellationToken cancellationToken)
    {
        await PublishMultiDeviceRosterCoreAsync(cancellationToken).ConfigureAwait(false);
        // Published devices authenticate directly with their roster certificate.
        // The initial multi-device transport has no P2P route to register.
        var account = RequireMultiDeviceAccount();
        await LookupMultiDeviceRosterCoreAsync(account.AccountKeyId, cancellationToken).ConfigureAwait(false);
        _ = OwnDeviceCertificateCore();
    }

    private Task<JsonElement> LookupMultiDeviceRosterCoreAsync(string ownerOrDeviceKeyId, CancellationToken cancellationToken, bool byDevice = false) =>
        ReadMultiDeviceRosterCoreAsync(ownerOrDeviceKeyId, cancellationToken, byDevice, resolvePublicationConflict: false);

    private async Task<JsonElement> ReadMultiDeviceRosterCoreAsync(string ownerOrDeviceKeyId, CancellationToken cancellationToken,
        bool byDevice, bool resolvePublicationConflict, EnvelopeHaServerClient.InboxRosterRead? started = null,
        Action? onAdvance = null, bool pendingRetry = false)
    {
        var identity = RequireIdentity();
        object body = byDevice ? new { device_key_id = ownerOrDeviceKeyId } : new { owner_key_id = ownerOrDeviceKeyId };
        JsonElement response;
        try
        {
            if (started is not null)
            {
                if (!byDevice || resolvePublicationConflict || !HasMultiDeviceAccount || DeviceRosterLookupForVerification is not null)
                    throw new InvalidOperationException("预读仅用于多设备收件。");
                response = Wire(await RequireHaServerCore().FinishInboxRosterAsync(started, ownerOrDeviceKeyId,
                    identity.IdentityJson, identity.KeyId, cancellationToken).ConfigureAwait(false));
            }
            else
            {
                response = DeviceRosterLookupForVerification is { } lookup ? await lookup(ownerOrDeviceKeyId, byDevice, cancellationToken).ConfigureAwait(false) :
                    Wire(await SendHaAuthorizedCoreAsync("v2/accounts/devices/lookup", "lookup_device_roster", body,
                    identity.IdentityJson, identity.KeyId, Guid.NewGuid().ToString("N"), cancellationToken).ConfigureAwait(false));
            }
        }
        catch (EnvelopeHaServerException error) when (byDevice &&
            (error.StatusCode == System.Net.HttpStatusCode.TooManyRequests || error.Code == "UPGRADE_REQUIRED"))
        {
            // The transport has already applied its bounded retry policy. This
            // is not a message-specific failure. Stop instead of retrying each
            // member or manufacturing a rejection/deferred receipt.
            throw new IOException("设备名单查询被限流或要求升级，本批暂停。", error);
        }
        catch (EnvelopeHaServerException error) when (byDevice && error.Code == "AUTH_FAILED" && error.Reason == "UNKNOWN_DEVICE")
        {
            throw new EnvelopeCiphertextRejectedException("发送方设备不在账户设备目录中。", error);
        }
        catch (Exception error) when (error is JsonException or InvalidDataException)
        {
            // A malformed directory response is not evidence about the envelope.
            // Leave the message eligible for retry without signing a rejection.
            throw new HttpRequestException("服务端设备名单响应无效。", error);
        }
        var roster = response.GetProperty("roster");
        var ownerId = roster.GetProperty("root_contact").GetProperty("key_id").GetString()!;
        var account = RequireMultiDeviceAccount();
        var expectedContact = ownerId == account.AccountKeyId ? account.AccountContactJson :
            _state.Contacts.FirstOrDefault(contact => contact.KeyId == ownerId)?.ContactJson ??
                // An address-book deletion cannot retarget a sealed child. Only
                // that outbound operation can use the original account tombstone.
                (pendingRetry && !byDevice && ownerId == ownerOrDeviceKeyId
                    ? account.ContactTombstones.GetValueOrDefault(ownerId)?.ContactJson : null) ??
                throw new EnvelopeCiphertextRejectedException("发送方账户不是已知联系人。");
        if (!byDevice && ownerId != ownerOrDeviceKeyId) throw new CryptographicException("设备名单账户不匹配。");
        MultiDeviceCommand(new { op = "verify_roster", roster, expected_root_contact = Wire(expectedContact),
            min_roster_version = account.RosterVersions.GetValueOrDefault(ownerId), now_unix_ms = MultiDeviceNow });
        var json = roster.GetRawText();
        var old = ownerId == account.AccountKeyId ? account.OwnRosterJson : account.PeerRosters.GetValueOrDefault(ownerId);
        var version = roster.GetProperty("roster_version").GetUInt64();
        if (resolvePublicationConflict)
        {
            if (account.RosterPublished || ownerId != account.AccountKeyId ||
                HaSequence.Parse(response.GetProperty("object_version").GetString()!) <= HaSequence.Parse(account.OwnRosterObjectVersion))
                throw new CryptographicException("未获得更新的已提交设备名单。");
        }
        else if (old is not null && version == account.RosterVersions.GetValueOrDefault(ownerId))
        {
            // Signature, expiry and minimum version have already been checked
            // on the fresh reply. Avoid re-parsing and canonicalizing identical
            // serialized rosters, still allowing equivalent key orderings.
            if (old != json && !JsonElementDeepEquals(Wire(old), roster)) throw new CryptographicException("相同设备名单版本的内容发生冲突。");
            if (ownerId != account.AccountKeyId || account.OwnRosterObjectVersion == response.GetProperty("object_version").GetString())
                return roster;
        }
        var previous = CloneClientStateCore(_state);
        account.RosterVersions[ownerId] = version;
        if (ownerId == account.AccountKeyId)
        {
            account.OwnRosterJson = json;
            account.OwnRosterObjectVersion = response.GetProperty("object_version").GetString()!;
            if (resolvePublicationConflict)
            {
                account.RosterPublished = true;
                account.RosterPublicationOperationId = null;
            }
        }
        else account.PeerRosters[ownerId] = json;
        try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
        catch { _state = previous; throw; }
        onAdvance?.Invoke();
        return roster;
    }

    private static bool JsonElementDeepEquals(JsonElement first, JsonElement second) => CanonicalJson(first) == CanonicalJson(second);
    private static string CanonicalJson(JsonElement value) => value.ValueKind switch
    {
        JsonValueKind.Object => "{" + string.Join(',', value.EnumerateObject().OrderBy(item => item.Name, StringComparer.Ordinal)
            .Select(item => JsonSerializer.Serialize(item.Name) + ":" + CanonicalJson(item.Value))) + "}",
        JsonValueKind.Array => "[" + string.Join(',', value.EnumerateArray().Select(CanonicalJson)) + "]",
        JsonValueKind.String => JsonSerializer.Serialize(value.GetString(), Json),
        _ => value.GetRawText(),
    };

    private JsonElement OwnDeviceCertificateCore() => DeviceCertificateForKey(Wire(RequireMultiDeviceAccount().OwnRosterJson), RequireIdentity().KeyId);

    private static EnvelopeDevicePair BindDevicePair(JsonElement sender, JsonElement recipient) =>
        new(sender.GetProperty("device_id").GetString()!, sender.GetProperty("generation").GetUInt64(),
            recipient.GetProperty("device_id").GetString()!, recipient.GetProperty("generation").GetUInt64());

    private async Task<ulong> ValidateRetryDeviceCoreAsync(PendingEnvelopeRecord pending, StoredContact contact,
        CancellationToken cancellationToken)
    {
        var account = RequireMultiDeviceAccount();
        if (pending.RecipientAccountKeyId is not { Length: > 0 } owner ||
            pending.Ha?.SenderKeyId != RequireIdentity().KeyId ||
            contact.KeyId != pending.RecipientKeyId || contact.KeyId == RequireIdentity().KeyId ||
            string.IsNullOrEmpty(pending.EnvelopeBase64) ||
            HaOutboundState.Hash(pending.EnvelopeBase64) != pending.Ha.EnvelopeSha256)
            throw new InvalidDataException("待发设备信封的身份或内容不匹配。");

        // Never authorize a fresh transport attempt from the contact captured
        // at sealing alone. A newer roster may have removed either endpoint.
        // Keep status/receipt verification for historical attempts independent.
        await EnsureMultiDeviceRosterCoreAsync(cancellationToken).ConfigureAwait(false);
        var roster = owner == account.AccountKeyId ? Wire(account.OwnRosterJson) :
            await ReadMultiDeviceRosterCoreAsync(owner, cancellationToken, byDevice: false,
                resolvePublicationConflict: false, pendingRetry: true).ConfigureAwait(false);
        var certificate = DeviceCertificateForKey(roster, pending.RecipientKeyId);
        var pair = BindDevicePair(OwnDeviceCertificateCore(), certificate);
        if (pair.SenderDeviceId != _state.DeviceId || pending.DevicePair is { } original && original != pair ||
            !JsonElementDeepEquals(certificate.GetProperty("device_contact"), Wire(contact.ContactJson)))
            throw new CryptographicException("待发设备与当前授权证书不匹配。");
        return roster.GetProperty("roster_version").GetUInt64();
    }
    private static JsonElement DeviceCertificateForKey(JsonElement roster, string keyId) => roster.GetProperty("devices").EnumerateArray()
        .SingleOrDefault(item => item.GetProperty("device_contact").GetProperty("key_id").GetString() == keyId) is var certificate &&
        certificate.ValueKind == JsonValueKind.Object ? certificate : throw new CryptographicException("设备已撤销或不在账户设备名单中。");

    private JsonElement SealMultiDeviceCore(JsonElement messageEvent, JsonElement senderCertificate, JsonElement senderRoster,
        JsonElement recipientCertificate, JsonElement recipientRoster, ulong counter) => MultiDeviceCommand(new
    {
        op = "seal", device_identity_json = RequireIdentity().IdentityJson, sender_certificate = senderCertificate,
        sender_roster = senderRoster, recipient_certificate = recipientCertificate, recipient_roster = recipientRoster,
        @event = messageEvent, message_counter = counter, now_unix_ms = MultiDeviceNow,
    });

    private JsonElement MultiDeviceEventCore(string kind, string logicalId, string recipientAccountId, object payload)
    {
        var account = RequireMultiDeviceAccount();
        var certificate = OwnDeviceCertificateCore();
        return JsonSerializer.SerializeToElement(new { version = 1, logical_message_id = logicalId,
            conversation_id = kind is "contact_sync" or "read_sync" ? account.AccountKeyId : "account:" + (string.CompareOrdinal(account.AccountKeyId, recipientAccountId) <= 0
                ? account.AccountKeyId + ":" + recipientAccountId : recipientAccountId + ":" + account.AccountKeyId),
            sender_account_id = account.AccountKeyId, recipient_account_id = recipientAccountId,
            sender_device_id = _state.DeviceId, sender_device_generation = certificate.GetProperty("generation").GetUInt64(),
            event_kind = kind, created_at_unix_ms = MultiDeviceNow, payload }, Json);
    }

    private JsonElement ContactSyncEventCore() => MultiDeviceEventCore("contact_sync", Guid.NewGuid().ToString("N"),
        RequireMultiDeviceAccount().AccountKeyId, new { contacts = _state.Contacts
            .Where(contact => RequireMultiDeviceAccount().ContactStamps.ContainsKey(contact.KeyId))
            .Select(contact => (Contact: contact, Deleted: false))
            .Concat(RequireMultiDeviceAccount().ContactTombstones.Values.Select(contact => (Contact: contact, Deleted: true))).Select(entry => new
        {
            contact = Wire(entry.Contact.ContactJson), remark = entry.Contact.Remark, deleted = entry.Deleted,
            revision = RequireMultiDeviceAccount().ContactStamps[entry.Contact.KeyId].Revision,
            author_device_id = RequireMultiDeviceAccount().ContactStamps[entry.Contact.KeyId].AuthorDeviceId,
        }).ToArray() });

    private async Task<ChatMessageRecord> SendMultiDeviceTextCoreAsync(string recipientKeyId, string text, CancellationToken cancellationToken,
        DeviceFile? attachment = null)
    {
        var phase = DeviceSendPhaseForVerification;
        phase?.Invoke("engine");
        await EnsureMultiDeviceRosterCoreAsync(cancellationToken).ConfigureAwait(false);
        phase?.Invoke("own_roster");
        await StageMultiDeviceContactSyncCoreAsync(cancellationToken).ConfigureAwait(false);
        phase?.Invoke("contacts");
        var account = RequireMultiDeviceAccount();
        var peer = _state.RequireContact(recipientKeyId);
        var peerRoster = await LookupMultiDeviceRosterCoreAsync(peer.KeyId, cancellationToken).ConfigureAwait(false);
        phase?.Invoke("peer_roster");
        if (peerRoster.GetProperty("devices").GetArrayLength() == 0) throw new InvalidOperationException("对方没有可接收的有效设备。");
        var ownRoster = Wire(account.OwnRosterJson);
        var events = attachment is null
            ? new[] { MultiDeviceEventCore("chat_text", Guid.NewGuid().ToString("N"), peer.KeyId,
                new { text = text.Trim(), peer_account_contact = Wire(peer.ContactJson) }) }
            : DeviceFileEvents(peer, attachment);
        var eventValue = events[0];
        var targets = peerRoster.GetProperty("devices").EnumerateArray().Select(certificate => (certificate, peerRoster))
            .Concat(ownRoster.GetProperty("devices").EnumerateArray().Where(certificate =>
                certificate.GetProperty("device_contact").GetProperty("key_id").GetString() != RequireIdentity().KeyId)
                .Select(certificate => (certificate, ownRoster))).ToArray();
        var counters = await ReserveMessageCountersCoreAsync(targets.Length * events.Length, cancellationToken).ConfigureAwait(false);
        phase?.Invoke("counters");
        var ownCertificate = OwnDeviceCertificateCore();
        var work = new OutboundWorkItem[counters.Count];
        var logicalId = MultiDeviceLogicalId(eventValue);
        void SealTarget(int index)
        {
            var (certificate, roster) = targets[index % targets.Length];
            var sealedEvent = SealMultiDeviceCore(events[index / targets.Length], ownCertificate, ownRoster, certificate, roster, counters[index]);
            var contact = _native.ParseContact(certificate.GetProperty("device_contact").GetRawText());
            work[index] = new(new StoredContact(contact.KeyId, contact.DisplayName, contact.ContactJson),
                sealedEvent.GetProperty("envelope_id").GetString()!, sealedEvent.GetProperty("envelope_b64").GetString()!, logicalId, index, work.Length,
                roster.GetProperty("root_contact").GetProperty("key_id").GetString(), BindDevicePair(ownCertificate, certificate));
        }
        // Each device uses its own reserved counter and independent native
        // request. Keep _gate, stable target order, and one atomic batch save.
        if (targets.Length == 1 || Environment.ProcessorCount == 1 || _native is not Native.EnvelopeNativeClient)
            for (var i = 0; i < work.Length; i++) SealTarget(i);
        else
        {
            try
            {
                Parallel.For(0, work.Length, new ParallelOptions
                {
                    MaxDegreeOfParallelism = Math.Min(3, Environment.ProcessorCount), CancellationToken = cancellationToken,
                }, SealTarget);
            }
            catch (AggregateException error)
            {
                System.Runtime.ExceptionServices.ExceptionDispatchInfo.Capture(error.Flatten().InnerExceptions[0]).Throw();
                throw;
            }
        }
        phase?.Invoke("sealed");
        var message = new ChatMessageRecord(work[0].EnvelopeId, peer.KeyId, MessageDirection.Outgoing, peer.KeyId,
            peer.DisplayLabel, eventValue.GetProperty("created_at_unix_ms").GetInt64(), counters[0], text.Trim(),
            work[0].EnvelopeBase64, DeliveryState.Pending, attachment?.Path, attachment?.Mime, attachment?.Name,
            LogicalMessageId: logicalId, DeliveryDetail: "已保存全部设备的独立待发信封。");
        foreach (var evt in events)
            account.AppliedEvents[MultiDeviceLogicalId(evt)] = DeviceHash(Encoding.UTF8.GetBytes(CanonicalJson(evt)));
        try { await StageOutboundBatchCoreAsync(work, cancellationToken, message).ConfigureAwait(false); }
        catch { foreach (var evt in events) account.AppliedEvents.Remove(MultiDeviceLogicalId(evt)); throw; }
        phase?.Invoke("staged");
        // The complete encrypted outbox is already durable. For large files
        // keep at most three HTTP stores in flight, but collect completed
        // responses before applying them to the state. A crash can replay
        // only the original, durably staged operations. Route checks still
        // run independently. Direct deliveries never enter this window.
        var fileWindow = attachment is not null && work.Length >= 48 &&
            _haServer is not null && DeviceEnvelopeDeliveryForVerification is null;
        var firstBatch = true;
        for (var offset = 0; offset < work.Length;)
        {
            var batch = work[offset..Math.Min(work.Length, offset + (fileWindow ? 48 : 3))];
            var started = new (object Body, Task<string> Request)?[batch.Length];
            var firstToDeliver = 0;
            var routedBatch = batch.Length > 1 && DeviceEnvelopeDeliveryForVerification is null &&
                HasDeviceRoutes && _haServer is not null;
            try
            {
                if (batch.Length > 1 && DeviceEnvelopeDeliveryForVerification is null &&
                    !HasDeviceRoutes && _haServer is { } server)
                {
                    var identity = RequireIdentity();
                    for (var i = 0; i < batch.Length; i++)
                    {
                        var pending = _state.PendingEnvelopes.Single(p => p.EnvelopeId == batch[i].EnvelopeId);
                        if (pending.Ha is not { } ha || MultiDeviceNow >= ha.NotAfterUnixMs) continue;
                        var body = StoreBody(pending, identity.IdentityJson);
                        var request = server.TryStartStore(body, identity.IdentityJson, identity.KeyId, ha.OperationId, cancellationToken, out var expired);
                        // Only the first child can move its ordinary discovery
                        // ahead of dispatch. Never rebind around in-flight I/O.
                        if (fileWindow && i > 0 && request is null)
                        {
                            // Commit the completed prefix before refreshing a
                            // stale endpoint. Resume from the first unsent ID.
                            Array.Resize(ref batch, i);
                            break;
                        }
                        var refreshFirst = (firstBatch || fileWindow) && i == 0 && expired;
                        if (refreshFirst)
                        {
                            Timing("store_refresh_start");
                            try
                            {
                                await server.DiscoverAsync(cancellationToken: cancellationToken).ConfigureAwait(false);
                                cancellationToken.ThrowIfCancellationRequested();
                                if (MultiDeviceNow >= ha.NotAfterUnixMs) break;
                                request = server.TryStartStore(body, identity.IdentityJson, identity.KeyId, ha.OperationId, cancellationToken, out _)
                                    ?? throw new IOException("主节点证明已失效，保留原待发信封。");
                            }
                            catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { throw; }
                            catch (Exception error)
                            {
                                // Discovery/signing errors precede the HTTP
                                // attempt. Do not feed them to the retry loop
                                // or rediscover again for this same child.
                                Timing("store_refresh_failed");
                                await CompleteOutboundDeliveryCoreAsync(pending.EnvelopeId,
                                    new("pending", DeliveryState.Pending, error.Message), cancellationToken).ConfigureAwait(false);
                                firstToDeliver = 1;
                                phase?.Invoke("target");
                                break;
                            }
                        }
                        if (request is not null) started[i] = (body, request);
                        if (refreshFirst) Timing("store_refresh_dispatched");
                        if (fileWindow && ((i + 1) % 3 == 0 || i + 1 == batch.Length))
                        {
                            var ok = await AwaitFileStoresAsync(started, i - i % 3, i + 1, cancellationToken)
                                .ConfigureAwait(false);
                            if (!ok)
                            {
                                Array.Resize(ref batch, i + 1);
                                fileWindow = false;
                                break;
                            }
                        }
                    }
                }
                if (routedBatch)
                {
                    // Route each child exactly once under the engine gate. A direct
                    // receipt, a local rejection or synchronous fallback is final
                    // for this attempt. Only deferred slots require a second pass.
                    for (var i = 0; i < batch.Length; i++)
                    {
                        cancellationToken.ThrowIfCancellationRequested();
                        var slot = i;
                        await DeliverHaEnvelopeCoreAsync(batch[i].Contact, batch[i].EnvelopeId, cancellationToken,
                            deferMailbox: (body, transfer) => started[slot] = (body, transfer)).ConfigureAwait(false);
                        if (started[i] is null)
                        {
                            phase?.Invoke("target");
                            if (fileWindow)
                            {
                                // Settle any earlier deferred replies before
                                // continuing past a direct or synchronous result.
                                Array.Resize(ref batch, i + 1);
                                break;
                            }
                        }
                        else if (fileWindow && ((i + 1) % 3 == 0 || i + 1 == batch.Length) &&
                            !await AwaitFileStoresAsync(started, i - i % 3, i + 1, cancellationToken).ConfigureAwait(false))
                        {
                            Array.Resize(ref batch, i + 1);
                            fileWindow = false;
                            break;
                        }
                    }
                }
                var allowBatch = true;
                for (var i = firstToDeliver; i < batch.Length; i++)
                {
                    if (routedBatch && started[i] is null) continue;
                    // The next request in order owns its normal completion
                    // and retry path. Only observe its siblings' readiness.
                    if (allowBatch && i + 1 < batch.Length && started[i] is { } first && started[i + 1] is not null)
                    {
                        if (!first.Request.IsCompleted)
                            await Task.WhenAny(first.Request).ConfigureAwait(false);
                        if (firstBatch && i == 0 && first.Request.IsCompletedSuccessfully)
                            await WaitForStoreSiblingsAsync(started, cancellationToken).ConfigureAwait(false);
                        var end = i;
                        while (end < batch.Length && started[end] is { } ready && ready.Request.IsCompletedSuccessfully)
                            end++;
                        if (end - i >= 2)
                        {
                            if (await TryCommitReadyStoresCoreAsync(batch, started, i, end, cancellationToken).ConfigureAwait(false))
                            {
                                for (var j = i; j < end; j++)
                                {
                                    Timing("receipt_done");
                                    phase?.Invoke("target");
                                }
                                i = end - 1;
                                continue;
                            }
                            allowBatch = false;
                        }
                    }
                    var item = batch[i];
                    if (DeviceEnvelopeDeliveryForVerification is { } deliver)
                        await CompleteOutboundDeliveryCoreAsync(item.EnvelopeId, await deliver(_state.PendingEnvelopes.Single(pending => pending.EnvelopeId == item.EnvelopeId), cancellationToken).ConfigureAwait(false), cancellationToken).ConfigureAwait(false);
                    else await DeliverHaEnvelopeCoreAsync(item.Contact, item.EnvelopeId, cancellationToken, started[i]).ConfigureAwait(false);
                    phase?.Invoke("target");
                }
            }
            finally
            {
                // On cancellation or persistence failure, drain in-flight I/O
                // before returning the gate. Uncommitted children stay durable.
                foreach (var attempt in started)
                    if (attempt is { } active)
                        try { await active.Request.ConfigureAwait(false); } catch { /* handled on the serial path */ }
            }
            offset += batch.Length;
            firstBatch = false;
        }
        // Each transport outcome has already recomputed and persisted the
        // logical message. Only persist a remaining local transition.
        var before = _state.Messages.Single(item => item.LogicalMessageId == logicalId);
        RefreshLogicalMessageDeliveryCore(logicalId);
        var current = _state.Messages.Single(item => item.LogicalMessageId == logicalId);
        if (current != before)
            await PersistCoreAsync(cancellationToken).ConfigureAwait(false);
        return current;
    }

    private static async Task<bool> AwaitFileStoresAsync(
        (object Body, Task<string> Request)?[] started, int start, int end, CancellationToken token)
    {
        for (var i = start; i < end; i++)
        {
            if (started[i] is not { } active) return false;
            try { await active.Request.ConfigureAwait(false); }
            catch (OperationCanceledException) when (token.IsCancellationRequested) { throw; }
            catch { return false; } // ordered path consumes the original failed task
        }
        return true;
    }

    // Only the first successful store in the first chunk can open a window.
    // All siblings share one timer. Leave failures, verification and retries
    // to the ordered commit path and never cancel a transfer on this timeout.
    private async Task WaitForStoreSiblingsAsync((object Body, Task<string> Request)?[] started,
        CancellationToken cancellationToken)
    {
        Task? deadline = null;
        try
        {
            for (var i = 1; i < started.Length && started[i] is { } next; i++)
            {
                if (!next.Request.IsCompleted)
                {
                    if (deadline is null)
                    {
                        deadline = Task.Delay(25, cancellationToken);
                        Timing("store_batch_wait");
                    }
                    var finished = await Task.WhenAny(next.Request, deadline).ConfigureAwait(false);
                    cancellationToken.ThrowIfCancellationRequested();
                    if (finished == deadline)
                    {
                        Timing("store_batch_timeout");
                        break;
                    }
                }
                if (!next.Request.IsCompletedSuccessfully) break;
            }
        }
        finally
        {
            if (deadline is not null) Timing("store_batch_resume");
        }
    }

    private async Task<EnvelopeImportResult> ImportMultiDeviceEnvelopeCoreAsync(string opaque, string? senderKeyId, CancellationToken cancellationToken,
        bool bindingSnapshot = false, JsonElement? freshBatchRoster = null)
    {
        var account = RequireMultiDeviceAccount();
        // Cached sender rosters can identify a sender for a manual import, never
        // override the directory's current by-device response.
        JsonElement[] rosters = freshBatchRoster is { } verified ? [verified] :
            bindingSnapshot ? [Wire(account.OwnRosterJson)] :
            senderKeyId is not null ? [await LookupMultiDeviceRosterCoreAsync(senderKeyId, cancellationToken, byDevice: true).ConfigureAwait(false)] :
            new[] { account.OwnRosterJson }.Concat(account.PeerRosters.Values).Select(Wire).ToArray();
        JsonElement opened = default;
        Exception? last = null;
        foreach (var roster in rosters)
        {
            foreach (var certificate in roster.GetProperty("devices").EnumerateArray().Where(certificate => senderKeyId is null ||
                certificate.GetProperty("device_contact").GetProperty("key_id").GetString() == senderKeyId))
            {
                try
                {
                    opened = MultiDeviceCommand(new { op = "open", device_identity_json = RequireIdentity().IdentityJson,
                        recipient_certificate = OwnDeviceCertificateCore(), recipient_roster = Wire(account.OwnRosterJson),
                        sender_certificate = certificate, sender_roster = roster, envelope_b64 = opaque, now_unix_ms = MultiDeviceNow });
                    break;
                }
                catch (Exception error) when (error is Native.EnvelopeNativeException or CryptographicException) { last = error; }
            }
            if (opened.ValueKind == JsonValueKind.Object) break;
        }
        if (opened.ValueKind != JsonValueKind.Object) throw new EnvelopeCiphertextRejectedException("设备信封无法认证或发送方设备已撤销。", last);
        if (senderKeyId is null && !bindingSnapshot)
            return await ImportMultiDeviceEnvelopeCoreAsync(opaque, opened.GetProperty("sender_key_id").GetString(), cancellationToken).ConfigureAwait(false);
        var eventValue = opened.GetProperty("event");
        var logicalId = MultiDeviceLogicalId(eventValue);
        var eventHash = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(CanonicalJson(eventValue))));
        var priorHash = account.AppliedEvents.GetValueOrDefault(logicalId);
        if (priorHash is not null && priorHash != eventHash) throw new EnvelopeCiphertextRejectedException("相同逻辑消息 ID 的认证内容发生冲突。");
        var envelopeId = opened.GetProperty("envelope_id").GetString()!;
        var transportSender = opened.GetProperty("sender_key_id").GetString()!;
        var descriptor = _state.RecipientResultOutbox.FirstOrDefault(item => item.EnvelopeId == envelopeId &&
            item.SenderKeyId == transportSender && item.RecipientKeyId == RequireIdentity().KeyId);
        if (descriptor is not null && descriptor.EnvelopeSha256 != HaOutboundState.Hash(opaque)) throw new EnvelopeCiphertextRejectedException("信封 ID 内容冲突。");
        if (descriptor?.Outcome == HaDeliveryState.Rejected) throw new EnvelopeCiphertextRejectedException("该设备信封已被拒收。");
        var needsApply = descriptor is not { BusinessApplied: true };
        var fromOwnDevice = eventValue.GetProperty("sender_account_id").GetString() == account.AccountKeyId;
        var peerId = eventValue.GetProperty(fromOwnDevice ? "recipient_account_id" : "sender_account_id").GetString()!;
        var priorMessage = _state.Messages.FirstOrDefault(item => item.LogicalMessageId == logicalId);
        var kind = eventValue.GetProperty("event_kind").GetString();
        var payload = eventValue.GetProperty("payload");
        if (freshBatchRoster.HasValue && kind != "chat_text") throw new SingleImportRequiredException();
        if (bindingSnapshot && kind != "contact_sync") throw new InvalidDataException("绑定联系人快照的事件类型无效。");
        if (kind is not (GroupDeviceKind or "chat_text" or "chat_file" or "contact_sync" or "read_sync")) throw new InvalidDataException("当前多设备版本不支持此事件类型。");
        if (kind == "read_sync" && (!fromOwnDevice || peerId != account.AccountKeyId))
            throw new EnvelopeCiphertextRejectedException("已读同步只允许本账户设备之间交换。");
        if (kind == "contact_sync" && (!fromOwnDevice || peerId != account.AccountKeyId)) throw new EnvelopeCiphertextRejectedException("联系人同步必须来自本账户设备。");
        if (payload.ValueKind != JsonValueKind.Object) throw new InvalidDataException("设备事件 payload 必须是对象。");
        if (kind is "chat_text" or "chat_file")
        {
            if (!payload.TryGetProperty("text", out var textValue) || textValue.ValueKind != JsonValueKind.String || string.IsNullOrWhiteSpace(textValue.GetString()) ||
                !payload.TryGetProperty("peer_account_contact", out var peerContactValue) || peerContactValue.ValueKind != JsonValueKind.Object)
                throw new InvalidDataException("设备私聊文本载荷字段无效。");
            if (ParseMultiDevicePayloadContactCore(peerContactValue).KeyId != eventValue.GetProperty("recipient_account_id").GetString())
                throw new EnvelopeCiphertextRejectedException("设备私聊的对方账户联系人不匹配。");
        }
        var senderAccountId = eventValue.GetProperty("sender_account_id").GetString()!;
        var recipientAccountId = eventValue.GetProperty("recipient_account_id").GetString()!;
        var expectedConversation = kind is "contact_sync" or "read_sync" ? account.AccountKeyId : "account:" +
            (string.CompareOrdinal(senderAccountId, recipientAccountId) <= 0 ? senderAccountId + ":" + recipientAccountId : recipientAccountId + ":" + senderAccountId);
        if (eventValue.GetProperty("conversation_id").GetString() != expectedConversation)
            throw new EnvelopeCiphertextRejectedException("设备消息的账户会话不匹配。");
        if (needsApply) EnsureFreshCounter(transportSender, opened.GetProperty("message_counter").GetUInt64());
        if (kind == GroupDeviceKind)
            return await ReceiveGroupDeviceCoreAsync(opened,eventValue,transportSender,opaque,eventHash,
                priorHash is not null,needsApply,cancellationToken).ConfigureAwait(false);
        if (kind == "chat_file")
            return await ReceiveDeviceFileAsync(opened, eventValue, transportSender, peerId, fromOwnDevice, opaque,
                eventHash, priorHash is not null, needsApply, cancellationToken).ConfigureAwait(false);
        if (priorHash is null)
        {
            if (kind == "contact_sync") ApplyContactSyncCore(payload);
            else if (kind == "read_sync") ApplyReadSyncCore(account, payload);
            else if (!_state.Contacts.Any(contact => contact.KeyId == peerId) && !account.ContactTombstones.ContainsKey(peerId) && fromOwnDevice)
            {
                var peerContact = ParseMultiDevicePayloadContactCore(payload.GetProperty("peer_account_contact"));
                if (peerContact.KeyId != peerId) throw new EnvelopeCiphertextRejectedException("镜像消息联系人与账户不匹配。");
                // A mirror may arrive before the authoritative contact snapshot.
                // Its provisional label is not a local edit and has no sync stamp.
                _state.Contacts.Add(StoredContact.FromSummary(peerContact));
            }
            account.AppliedEvents[logicalId] = eventHash;
        }
        if (needsApply) RecordReceivedCounter(transportSender, opened.GetProperty("message_counter").GetUInt64());
        var peer = _state.Contacts.FirstOrDefault(contact => contact.KeyId == peerId) ?? account.ContactTombstones.GetValueOrDefault(peerId);
        var message = priorMessage ?? new ChatMessageRecord(envelopeId, peerId,
            fromOwnDevice ? MessageDirection.Outgoing : MessageDirection.Incoming, peerId, peer?.DisplayLabel ?? account.AccountDisplayName,
            eventValue.GetProperty("created_at_unix_ms").GetInt64(), opened.GetProperty("message_counter").GetUInt64(),
            kind == "chat_text" ? payload.GetProperty("text").GetString()! : kind == "read_sync" ? "已读同步" : "联系人同步", opaque,
            fromOwnDevice ? DeliveryState.Sent : DeliveryState.Received, IsHidden: kind != "chat_text", LogicalMessageId: logicalId,
            IsRead: fromOwnDevice || kind != "chat_text" || account.EarlyReadIds.Remove(logicalId));
        if (priorMessage is null && priorHash is null) _state.Messages.Add(message);
        if (needsApply && !bindingSnapshot) StageRecipientResultCore(transportSender, RequireIdentity().KeyId, envelopeId, opaque, message, null);
        return new(message with { EnvelopeId = envelopeId }, priorHash is not null)
        {
            ReadObservation = kind == "read_sync" && priorHash is null && ReadSyncForVerification is not null
                ? ReadObservationCore("read_applied", envelopeId, eventValue) : null,
        };
    }

    private void ApplyContactSyncCore(JsonElement payload)
    {
        var account = RequireMultiDeviceAccount();
        if (!payload.TryGetProperty("contacts", out var entries) || entries.ValueKind != JsonValueKind.Array) throw new InvalidDataException("联系人同步缺少 contacts 数组。");
        foreach (var entry in entries.EnumerateArray())
        {
            if (entry.ValueKind != JsonValueKind.Object || !entry.TryGetProperty("contact", out var contactValue) || contactValue.ValueKind != JsonValueKind.Object ||
                !entry.TryGetProperty("revision", out var revisionValue) || revisionValue.ValueKind != JsonValueKind.Number || !revisionValue.TryGetUInt64(out _) ||
                !entry.TryGetProperty("author_device_id", out var authorValue) || authorValue.ValueKind != JsonValueKind.String ||
                entry.TryGetProperty("deleted", out var deletedCheck) && deletedCheck.ValueKind is not (JsonValueKind.True or JsonValueKind.False) ||
                entry.TryGetProperty("remark", out var remarkCheck) && remarkCheck.ValueKind is not (JsonValueKind.String or JsonValueKind.Null))
                throw new InvalidDataException("联系人同步条目字段无效。");
            var contact = ParseMultiDevicePayloadContactCore(contactValue);
            if (contact.KeyId == account.AccountKeyId) continue;
            var revision = entry.GetProperty("revision").GetUInt64();
            var author = entry.GetProperty("author_device_id").GetString()!;
            if (revision == 0 || revision > (1UL << 53) - 1 || string.IsNullOrWhiteSpace(author) || author.Length > 256)
                throw new InvalidDataException("联系人同步逻辑版本无效。");
            var ownRoster = Wire(account.OwnRosterJson);
            if (!ownRoster.GetProperty("devices").EnumerateArray().Any(item => item.GetProperty("device_id").GetString() == author) &&
                !ownRoster.GetProperty("revoked_device_ids").EnumerateArray().Any(item => item.GetString() == author))
                throw new EnvelopeCiphertextRejectedException("联系人逻辑版本的作者不是账户授权设备。");
            account.ContactClock = Math.Max(account.ContactClock, revision);
            var incomingStamp = new MultiDeviceContactStamp(revision, author);
            var priorStamp = account.ContactStamps.GetValueOrDefault(contact.KeyId);
            var order = priorStamp is null ? 1 : revision.CompareTo(priorStamp.Revision);
            if (order == 0 && priorStamp is not null) order = string.CompareOrdinal(author, priorStamp.AuthorDeviceId);
            if (order < 0) continue;
            var previous = _state.Contacts.FirstOrDefault(item => item.KeyId == contact.KeyId);
            var previousTombstone = account.ContactTombstones.GetValueOrDefault(contact.KeyId);
            var remark = entry.TryGetProperty("remark", out var value) && value.ValueKind == JsonValueKind.String ? value.GetString() : null;
            var deleted = entry.TryGetProperty("deleted", out var deletedValue) && deletedValue.GetBoolean();
            if ((previous ?? previousTombstone) is { } priorContact && order == 0)
            {
                var priorEntry = JsonSerializer.SerializeToElement(new { contact = Wire(priorContact.ContactJson), remark = priorContact.Remark,
                    deleted = previous is null, revision, author_device_id = author }, Json);
                var normalizedEntry = JsonSerializer.SerializeToElement(new { contact = Wire(contact.ContactJson), remark, deleted, revision, author_device_id = author }, Json);
                if (!JsonElementDeepEquals(normalizedEntry, priorEntry)) throw new EnvelopeCiphertextRejectedException("同一联系人逻辑版本的内容发生冲突。");
                continue;
            }
            _state.Contacts.RemoveAll(item => item.KeyId == contact.KeyId);
            var merged = new StoredContact(contact.KeyId, contact.DisplayName, contact.ContactJson, remark, HumanVerified: previous?.HumanVerified ?? false);
            if (deleted) account.ContactTombstones[contact.KeyId] = merged;
            else { _state.Contacts.Add(merged); account.ContactTombstones.Remove(contact.KeyId); }
            account.ContactStamps[contact.KeyId] = incomingStamp;
        }
    }

    private static bool IsReadId(string id, string accountId) =>
        id.Length == 65 && id[32] == ':' && id[..32] != accountId &&
        id[..32].All(Uri.IsHexDigit) && id[33..].All(Uri.IsHexDigit);

    private void ApplyReadSyncCore(MultiDeviceAccountState account, JsonElement payload)
    {
        if (!payload.TryGetProperty("read_ids", out var ids) || ids.ValueKind != JsonValueKind.Array ||
            ids.GetArrayLength() is < 1 or > 128)
            throw new EnvelopeCiphertextRejectedException("已读同步列表无效。");
        var remaining = new HashSet<string>(StringComparer.Ordinal);
        foreach (var value in ids.EnumerateArray())
            if (value.ValueKind != JsonValueKind.String || value.GetString() is not { } id ||
                !IsReadId(id, account.AccountKeyId) || !remaining.Add(id))
                throw new EnvelopeCiphertextRejectedException("已读同步消息标识无效。");
        for (var i = 0; i < _state.Messages.Count && remaining.Count > 0; i++)
        {
            var message = _state.Messages[i];
            if (message.Direction == MessageDirection.Incoming && !message.IsHidden &&
                message.LogicalMessageId is { } id && remaining.Remove(id) && !message.IsRead)
                _state.Messages[i] = message with { IsRead = true };
        }
        // A sibling can read its copy before our mailbox has delivered ours.
        account.EarlyReadIds.UnionWith(remaining.Where(id => !account.AppliedEvents.ContainsKey(id)));
    }

    private async Task StageMultiDeviceReadSyncCoreAsync(CancellationToken cancellationToken)
    {
        var account = RequireMultiDeviceAccount();
        if (account.PendingReadIds.Count == 0) return;
        var ids = account.PendingReadIds.Take(128).ToArray();
        var evt = MultiDeviceEventCore("read_sync", Guid.NewGuid().ToString("N"), account.AccountKeyId,
            new { read_ids = ids });
        await StageOwnDeviceSyncCoreAsync(evt, () => account.PendingReadIds.ExceptWith(ids),
            () => account.PendingReadIds.UnionWith(ids), cancellationToken).ConfigureAwait(false);
    }

    private async Task StageMultiDeviceContactSyncCoreAsync(CancellationToken cancellationToken)
    {
        if (_state.MultiDeviceAccount is null) return;
        var account = RequireMultiDeviceAccount();
        if (!account.ContactSyncDirty) return;
        await StageOwnDeviceSyncCoreAsync(ContactSyncEventCore(), () => account.ContactSyncDirty = false,
            () => account.ContactSyncDirty = true, cancellationToken).ConfigureAwait(false);
    }

    private async Task StageOwnDeviceSyncCoreAsync(JsonElement eventValue, Action staged, Action rollback,
        CancellationToken cancellationToken)
    {
        var account = RequireMultiDeviceAccount();
        var roster = Wire(account.OwnRosterJson);
        var targets = roster.GetProperty("devices").EnumerateArray().Where(certificate =>
            certificate.GetProperty("device_contact").GetProperty("key_id").GetString() != RequireIdentity().KeyId).ToArray();
        if (targets.Length == 0)
        {
            staged();
            try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
            catch { rollback(); throw; }
            return;
        }
        var logicalId = MultiDeviceLogicalId(eventValue);
        var counters = await ReserveMessageCountersCoreAsync(targets.Length, cancellationToken).ConfigureAwait(false);
        var work = targets.Select((certificate, index) =>
        {
            var sealedEvent = SealMultiDeviceCore(eventValue, OwnDeviceCertificateCore(), roster, certificate, roster, counters[index]);
            var contact = _native.ParseContact(certificate.GetProperty("device_contact").GetRawText());
            return new OutboundWorkItem(StoredContact.FromSummary(contact), sealedEvent.GetProperty("envelope_id").GetString()!,
                sealedEvent.GetProperty("envelope_b64").GetString()!, logicalId, index, targets.Length, account.AccountKeyId,
                BindDevicePair(OwnDeviceCertificateCore(), certificate));
        }).ToArray();
        staged();
        try { await StageOutboundBatchCoreAsync(work, cancellationToken).ConfigureAwait(false); }
        catch { rollback(); throw; }
        if (ReadSyncForVerification is not null && eventValue.GetProperty("event_kind").GetString() == "read_sync")
            foreach (var child in work)
                ReportReadSyncCore(ReadObservationCore("read_sent", child.EnvelopeId, eventValue));
    }

    private void RefreshMultiDeviceDeliveryCore(string logicalId, string? detail)
    {
        var accountId = RequireMultiDeviceAccount().AccountKeyId;
        var children = _state.PendingEnvelopes.Where(item => item.LogicalMessageId == logicalId && item.RecipientAccountKeyId != accountId).ToArray();
        if (children.Length == 0) return;
        var delivered = children.GroupBy(item => item.RecipientKeyId)
            .Where(group => group.All(item => item.Ha?.DeliveryState == HaDeliveryState.Delivered))
            .SelectMany(group => group).ToArray();
        if (_state.Messages.Any(m=>m.LogicalMessageId==logicalId && m.ConversationId.StartsWith("grp-",StringComparison.Ordinal))
            && delivered.Length != children.Length) delivered = [];
        var live = children.Where(item => item.Ha?.DeliveryState is not (HaDeliveryState.Expired or HaDeliveryState.Rejected)).ToArray();
        var verified = delivered.Length > 0 ? HaDeliveryState.Delivered :
            children.All(item => item.Ha?.DeliveryState == HaDeliveryState.Rejected) ? HaDeliveryState.Rejected :
            live.Length == 0 ? HaDeliveryState.Expired :
            live.Any(item => item.Ha?.DeliveryState == HaDeliveryState.Deferred) ? HaDeliveryState.Deferred : HaDeliveryState.Pending;
        var state = verified == HaDeliveryState.Delivered ? DeliveryState.Delivered :
            live.Length == 0 || live.All(item => item.DeliveryState == DeliveryState.Failed) ? DeliveryState.Failed :
            live.Any(item => item.DeliveryState == DeliveryState.ServerMailbox) ? DeliveryState.ServerMailbox : DeliveryState.Pending;
        var storage = (live.Length == 0 ? children : live).Max(item => item.Ha?.StorageState ?? HaStorageState.LocalPending);
        for (var index = 0; index < _state.Messages.Count; index++)
        {
            var message = _state.Messages[index];
            if (message.LogicalMessageId != logicalId) continue;
            _state.Messages[index] = message with { DeliveryState = state, StorageState = storage, VerifiedDeliveryState = verified,
                DeliveryDetail = detail ?? message.DeliveryDetail, VerifiedRecipientResultJson = delivered.Length > 0
                    ? JsonSerializer.Serialize(delivered.Select(item => item.Ha!.RecipientResultJson)) : message.VerifiedRecipientResultJson };
        }
    }

    private void EnsureMultiDeviceFeatureAvailable(string feature)
    {
        if (_state.MultiDeviceAccount is not null) throw new NotSupportedException($"多设备账户当前支持联系人和私聊文本；{feature}尚未接入。");
    }

    public async Task RevokeAccountDeviceAsync(string deviceId, CancellationToken cancellationToken = default)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            var account = RequireMultiDeviceAccount();
            if (account.RootIdentityJson is null) throw new InvalidOperationException("请在保存账户恢复凭据的设备上撤销设备。");
            if (deviceId == _state.DeviceId) throw new InvalidOperationException("请从另一台恢复设备撤销当前设备，或清空本机身份。");
            await EnsureMultiDeviceRosterCoreAsync(cancellationToken).ConfigureAwait(false);
            var oldRoster = Wire(account.OwnRosterJson);
            if (!oldRoster.GetProperty("devices").EnumerateArray().Any(item => item.GetProperty("device_id").GetString() == deviceId))
            {
                if (oldRoster.GetProperty("revoked_device_ids").EnumerateArray().Any(item => item.GetString() == deviceId)) return;
                throw new InvalidOperationException("没有找到要撤销的设备。");
            }
            var now = MultiDeviceNow;
            var roster = MultiDeviceCommand(new { op = "create_roster", root_identity_json = account.RootIdentityJson,
                roster_version = checked(oldRoster.GetProperty("roster_version").GetUInt64() + 1),
                devices = oldRoster.GetProperty("devices").EnumerateArray().Where(item => item.GetProperty("device_id").GetString() != deviceId).ToArray(),
                revoked_device_ids = oldRoster.GetProperty("revoked_device_ids").EnumerateArray().Select(item => item.GetString()!).Append(deviceId).ToArray(),
                now_unix_ms = now, roster_expires_at_unix_ms = checked(now + DeviceLifetimeMs) }).GetProperty("roster");
            var before = CloneClientStateCore(_state);
            account.OwnRosterJson = roster.GetRawText();
            account.RosterVersions[account.AccountKeyId] = roster.GetProperty("roster_version").GetUInt64();
            account.RosterPublished = false;
            account.RosterPublicationOperationId = Guid.NewGuid().ToString("N");
            try { await PersistCoreAsync(cancellationToken).ConfigureAwait(false); }
            catch { _state = before; throw; }
            await PublishMultiDeviceRosterCoreAsync(cancellationToken).ConfigureAwait(false);
        }
        finally { _gate.Release(); }
        RaiseStateChanged();
    }

    private static string MultiDeviceLogicalId(JsonElement eventValue) => eventValue.GetProperty("sender_account_id").GetString() + ":" +
        eventValue.GetProperty("logical_message_id").GetString();

    private ContactSummary ParseMultiDevicePayloadContactCore(JsonElement contact)
    {
        try { return _native.ParseContact(contact.GetRawText()); }
        catch (Native.EnvelopeNativeException error) { throw new EnvelopeCiphertextRejectedException("设备事件的账户联系人格式或密钥无效。", error); }
    }

    private void MarkMultiDeviceContactChangedCore(string contactId)
    {
        if (_state.MultiDeviceAccount is not { } account) return;
        var next = checked(Math.Max(account.ContactClock, account.ContactStamps.GetValueOrDefault(contactId)?.Revision ?? 0) + 1);
        if (next > (1UL << 53) - 1) throw new OverflowException("联系人逻辑版本已用尽。");
        account.ContactClock = next;
        account.ContactStamps[contactId] = new(next, _state.DeviceId);
        account.ContactTombstones.Remove(contactId);
    }
}
