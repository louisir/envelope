using Envelope.Windows.Core.Models;
using Envelope.Windows.Core.Native;

namespace Envelope.Windows.Core.Application;

public sealed partial class EnvelopeClientEngine
{
    public ContactSummary PreviewContactImport(string contactOrIntroJson)
    {
        var parsed = ParseContactOrIntro(contactOrIntroJson);
        if (parsed.Summary.KeyId == (_state.MultiDeviceAccount?.AccountKeyId ?? RequireIdentity().KeyId))
            throw new InvalidOperationException("不能把本机身份添加为联系人。");
        return parsed.Summary;
    }

    public async Task<StoredContact> ImportHumanVerifiedContactAsync(
        string contactOrIntroJson,
        string? remark = null,
        CancellationToken cancellationToken = default)
    {
        EnsureInitialized();
        var parsed = ParseContactOrIntro(contactOrIntroJson);
        if (parsed.Summary.KeyId == (_state.MultiDeviceAccount?.AccountKeyId ?? RequireIdentity().KeyId))
            throw new InvalidOperationException("不能把本机身份添加为联系人。");

        var contact = new StoredContact(
            parsed.Summary.KeyId,
            parsed.Summary.DisplayName,
            parsed.Summary.ContactJson,
            string.IsNullOrWhiteSpace(remark) ? null : remark.Trim(),
            parsed.DeviceId,
            parsed.P2pTicket,
            string.IsNullOrWhiteSpace(parsed.P2pTicket)
                ? null
                : DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(),
            HumanVerified: true);
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            await SaveContactChangeCoreAsync(contact, cancellationToken).ConfigureAwait(false);
        }
        finally
        {
            _gate.Release();
        }
        RaiseStateChanged();
        return contact;
    }

    public async Task SetContactHumanVerificationAsync(
        string keyId,
        bool verified,
        CancellationToken cancellationToken = default)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            var contact = _state.RequireContact(keyId);
            await SaveContactChangeCoreAsync(contact with { HumanVerified = verified }, cancellationToken, localOnly: true)
                .ConfigureAwait(false);
        }
        finally
        {
            _gate.Release();
        }
        RaiseStateChanged();
    }

    // Commit the entry, its Lamport stamp, and the snapshot work flag together.
    // Failed writes must not leak into an unrelated background sync.
    private async Task SaveContactChangeCoreAsync(StoredContact contact, CancellationToken cancellationToken,
        bool localOnly = false, bool delete = false)
    {
        var key = contact.KeyId;
        var account = _state.MultiDeviceAccount;
        if (!delete && key == (account?.AccountKeyId ?? RequireIdentity().KeyId))
            throw new InvalidOperationException("不能把本机身份添加为联系人。");
        var contacts = _state.Contacts.ToArray();
        var stamp = account?.ContactStamps.GetValueOrDefault(key);
        var tombstone = account?.ContactTombstones.GetValueOrDefault(key);
        var clock = account?.ContactClock ?? 0;
        var dirty = account?.ContactSyncDirty ?? false;
        try
        {
            if (!localOnly && account is not null)
            {
                MarkMultiDeviceContactChangedCore(key);
                if (delete) account.ContactTombstones[key] = contact;
                account.ContactSyncDirty = true;
            }
            _state.Contacts.RemoveAll(item => item.KeyId == key);
            if (!delete) _state.Contacts.Add(contact);
            await PersistCoreAsync(cancellationToken).ConfigureAwait(false);
        }
        catch
        {
            _state.Contacts.Clear();
            _state.Contacts.AddRange(contacts);
            if (account is not null)
            {
                account.ContactClock = clock;
                account.ContactSyncDirty = dirty;
                if (stamp is null) account.ContactStamps.Remove(key);
                else account.ContactStamps[key] = stamp;
                if (tombstone is null) account.ContactTombstones.Remove(key);
                else account.ContactTombstones[key] = tombstone;
            }
            throw;
        }
    }

    // Classify the error only. Never accept or save a contact based on shape.
    private static bool LooksLikeIntro(string json)
    {
        try
        {
            using var document = System.Text.Json.JsonDocument.Parse(json);
            var root = document.RootElement;
            return root.ValueKind == System.Text.Json.JsonValueKind.Object &&
                   root.TryGetProperty("contact", out _) && root.TryGetProperty("device_id", out _) &&
                   root.TryGetProperty("capabilities", out _);
        }
        catch (System.Text.Json.JsonException) { return false; }
    }

    private (ContactSummary Summary, string? DeviceId, string? P2pTicket) ParseContactOrIntro(
        string contactOrIntroJson)
    {
        try
        {
            return (_native.ParseContact(contactOrIntroJson), null, null);
        }
        // Only single-device accounts accept a legacy introduction. On a
        // multi-device account preserve the contact validation failure instead
        // of reporting a normal malformed contact as an unsupported feature.
        catch (EnvelopeNativeException)
        {
            if (_state.MultiDeviceAccount is not null)
            {
                if (LooksLikeIntro(contactOrIntroJson))
                    throw new NotSupportedException("多设备账户不支持旧版互加邀请。请使用对方的账户联系人资料。");
                throw;
            }
            var bundle = _native.VerifyIntroBundle(contactOrIntroJson);
            return (_native.ParseContact(bundle.ContactJson), bundle.DeviceId, bundle.P2pTicket);
        }
    }
}
