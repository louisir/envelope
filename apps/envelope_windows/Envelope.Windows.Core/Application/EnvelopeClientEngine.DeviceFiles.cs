using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Models;
using Envelope.Windows.Core.Native;

namespace Envelope.Windows.Core.Application;

public sealed partial class EnvelopeClientEngine
{
    private const int DevicePartSize = 512 * 1024;
    private const int DeviceLimit = 64 * 1024 * 1024;
    private const int HistoryLimit = 128 * 1024 * 1024;
    private const string PackageDomain = "envelope.device-package.v1";
    private const string HistoryMime = "application/vnd.envelope.device-history.v1";
    private const string PackageMime = "application/vnd.envelope.device-package.v1";
    private sealed record DeviceFile(string Path, string Name, string Mime, byte[] Data);
    private static string DeviceHash(byte[] data) => Convert.ToHexString(SHA256.HashData(data));
    private static string LowerHash(byte[] data) => DeviceHash(data).ToLowerInvariant();
    private static void Valid(bool ok)
    {
        if (!ok) throw new InvalidDataException("账户、设备或文件校验失败。");
    }
    private static string Field(JsonElement obj, string key) => obj.GetProperty(key).GetString()
        ?? throw new InvalidDataException("缺少必要字段。");

    private static async Task<DeviceFile> ReadDeviceFileAsync(string path, string mime, CancellationToken ct)
    {
        await using var input = File.OpenRead(path);
        if (input.Length > DeviceLimit) throw new InvalidDataException("多设备文件不能超过 64 MiB。");
        var bytes = new byte[checked((int)input.Length)];
        await input.ReadExactlyAsync(bytes, ct).ConfigureAwait(false);
        Valid(input.ReadByte() == -1);
        return new(path, SafeFileName(Path.GetFileName(path)), mime, bytes);
    }

    private async Task<ChatMessageRecord> SendDeviceFileAsync(string key, string path, string mime, CancellationToken ct)
    {
        var file = await ReadDeviceFileAsync(path, mime, ct).ConfigureAwait(false);
        await _gate.WaitAsync(ct).ConfigureAwait(false);
        try
        {
            // Archive the bytes that were sealed even if the user later edits or removes the original.
            var copy = UniquePath(_paths.Received, file.Name);
            await WriteNewFileAsync(copy, file.Data, ct).ConfigureAwait(false);
            try
            {
                return await SendMultiDeviceTextCoreAsync(key, "文件：" + file.Name, ct,
                    file with { Path = copy }).ConfigureAwait(false);
            }
            catch
            {
                if (!_state.Messages.Any(m => m.AttachmentPath == copy))
                    DeleteManagedFileOrThrow(copy, _paths.Received);
                throw;
            }
        }
        finally { _gate.Release(); RaiseStateChanged(); }
    }

    private JsonElement[] DeviceFileEvents(StoredContact peer, DeviceFile file)
    {
        var id = Guid.NewGuid().ToString("N");
        var count = Math.Max(1, (file.Data.Length + DevicePartSize - 1) / DevicePartSize);
        var hash = LowerHash(file.Data);
        return Enumerable.Range(0, count).Select(i => {
            var bytes = file.Data.AsSpan(i * DevicePartSize, Math.Min(DevicePartSize, file.Data.Length - i * DevicePartSize)).ToArray();
            return MultiDeviceEventCore("chat_file", i == 0 ? id : $"{id}-{i}", peer.KeyId, new {
                text = "文件：" + file.Name, peer_account_contact = Wire(peer.ContactJson), transfer = id,
                name = file.Name, mime = file.Mime, size = file.Data.Length, sha256 = hash,
                index = i, part_hash = LowerHash(bytes), data = Convert.ToBase64String(bytes)
            });
        }).ToArray();
    }

    private async Task<EnvelopeImportResult> ReceiveDeviceFileAsync(JsonElement opened, JsonElement evt, string sender,
        string peerId, bool own, string opaque, string hash, bool duplicate, bool apply, CancellationToken ct)
    {
        var p = evt.GetProperty("payload");
        var transfer = Field(p, "transfer");
        var logical = Field(evt,"sender_account_id") + ":" + transfer;
        var size = p.GetProperty("size").GetInt32();
        var index = p.GetProperty("index").GetInt32();
        var count = Math.Max(1, (size + DevicePartSize - 1) / DevicePartSize);
        var name = SafeFileName(Field(p,"name"));
        var mime = Field(p,"mime");
        Valid(Regex.IsMatch(transfer, "^[0-9a-f]{32}$") && size >= 0 && size <= DeviceLimit &&
              index >= 0 && index < count && mime.Length <= 256 &&
              Field(evt,"logical_message_id") == (index == 0 ? transfer : $"{transfer}-{index}"));
        var bytes = Convert.FromBase64String(Field(p,"data"));
        Valid(bytes.Length == Math.Min(DevicePartSize, size - index * DevicePartSize) && LowerHash(bytes) == Field(p,"part_hash"));
        var a = RequireMultiDeviceAccount();
        var eid = Field(opened,"envelope_id");
        var counter = opened.GetProperty("message_counter").GetUInt64();
        string? path = null;
        if (!duplicate)
        {
            var header = JsonSerializer.Serialize(new {sender, peerId, name, mime, size, sha = Field(p,"sha256")});
            var parts = a.FileParts.GetValueOrDefault(logical) ?? new();
            Valid(!a.FileHeaders.TryGetValue(logical, out var old) || old == header);
            Valid(!parts.ContainsKey(index) && _state.Messages.All(m => m.LogicalMessageId != logical || m.IsHidden));
            if (parts.Count + 1 == count)
            {
                using var stream = new MemoryStream(size);
                for (int i = 0; i < count; i++)
                    stream.Write(i == index ? bytes : Convert.FromBase64String(parts[i]));
                var all = stream.ToArray();
                Valid(all.Length == size && LowerHash(all) == Field(p,"sha256"));
                path = UniquePath(_paths.Received, name);
                await WriteNewFileAsync(path, all, ct).ConfigureAwait(false);
                a.FileParts.Remove(logical);
                a.FileHeaders.Remove(logical);
            }
            else
            {
                Valid(a.FileParts.Count < 128 && a.FileParts.Values.Sum(x => x.Values.Sum(v => (long)v.Length)) < HistoryLimit);
                a.FileHeaders[logical] = header;
                parts.Add(index, Field(p,"data"));
                a.FileParts[logical] = parts;
            }
            a.AppliedEvents.Add(MultiDeviceLogicalId(evt), hash);
        }
        if (apply) RecordReceivedCounter(sender, counter);
        var msg = new ChatMessageRecord(eid, peerId, own ? MessageDirection.Outgoing : MessageDirection.Incoming,
            peerId, _state.Contacts.FirstOrDefault(x => x.KeyId == peerId)?.DisplayLabel ?? peerId,
            evt.GetProperty("created_at_unix_ms").GetInt64(), counter, "文件：" + name, "",
            own ? DeliveryState.Sent : DeliveryState.Received, path, mime, name,
            IsHidden: path is null, LogicalMessageId: logical, IsRead: own || path is null || a.EarlyReadIds.Remove(logical));
        if (!duplicate && path is not null) _state.Messages.Add(msg);
        if (apply) StageRecipientResultCore(sender, RequireIdentity().KeyId, eid, opaque, msg, FileChunkMime);
        return new(msg, duplicate);
    }

    // Offline objects are addressed to the last verified active device set.
    // The outer signature covers every ciphertext, including the other copies.
    private JsonElement CheckedDirectory(string owner)
    {
        var a = RequireMultiDeviceAccount();
        var own = owner == a.AccountKeyId;
        var contact = own ? a.AccountContactJson : _state.RequireContact(owner).ContactJson;
        var roster = Wire(own ? a.OwnRosterJson : a.PeerRosters.GetValueOrDefault(owner)
            ?? throw new InvalidOperationException("请先联网更新对方的设备名单。"));
        MultiDeviceCommand(new { op = "verify_roster", roster, expected_root_contact = Wire(contact),
            min_roster_version = a.RosterVersions.GetValueOrDefault(owner), now_unix_ms = MultiDeviceNow });
        if (own) DeviceCertificateForKey(roster, RequireIdentity().KeyId);
        return roster;
    }

    private byte[] SignedDeviceObject(string kind, object data)
    {
        var body = JsonSerializer.SerializeToUtf8Bytes(data, Json);
        Valid(body.Length <= HistoryLimit * 2);
        var a = RequireMultiDeviceAccount();
        var device = RequireIdentity();
        var input = $"{kind}:{a.AccountKeyId}:{device.KeyId}:{LowerHash(body)}";
        var sig = _native.SignContextPayload(device.IdentityJson, PackageDomain, input);
        return JsonSerializer.SerializeToUtf8Bytes(new { kind, account = a.AccountKeyId, device = device.KeyId,
            body = Convert.ToBase64String(body), signature = sig.Signature }, Json);
    }

    private (JsonElement Body, string Account, string Device, string Contact) CheckDeviceObject(byte[] raw, string kind)
    {
        using var document = JsonDocument.Parse(raw);
        var root = document.RootElement;
        Valid(Field(root,"kind") == kind && root.EnumerateObject().Select(x=>x.Name).Distinct().Count()==5 &&
              root.EnumerateObject().Count()==5);
        var owner = Field(root,"account");
        var device = Field(root,"device");
        CheckedDirectory(RequireMultiDeviceAccount().AccountKeyId);
        var contact = DeviceCertificateForKey(CheckedDirectory(owner), device).GetProperty("device_contact").GetRawText();
        var body = Convert.FromBase64String(Field(root,"body"));
        var verified = _native.VerifyContactSignature(contact, PackageDomain, $"{kind}:{owner}:{device}:{LowerHash(body)}", Field(root,"signature"));
        Valid(verified.Valid && verified.KeyId == device);
        return (JsonSerializer.Deserialize<JsonElement>(body), owner, device, contact);
    }

    private static object FileData(DeviceFile f) => new { name = f.Name, mime = f.Mime, size = f.Data.Length,
        sha256 = LowerHash(f.Data), data = Convert.ToBase64String(f.Data) };

    private static DeviceFile? DecodeDeviceFile(JsonElement row)
    {
        if (!row.TryGetProperty("file", out var f) || f.ValueKind == JsonValueKind.Null) return null;
        var bytes = Convert.FromBase64String(Field(f, "data"));
        Valid(bytes.Length <= DeviceLimit && bytes.Length == f.GetProperty("size").GetInt32() &&
            LowerHash(bytes) == Field(f,"sha256") && Field(f,"mime").Length <= 256);
        return new("", SafeFileName(Field(f,"name")), Field(f,"mime"), bytes);
    }

    private async Task<string> SealDevicePackageAsync(string peer, string text, DeviceFile? file, CancellationToken ct)
    {
        var a = RequireMultiDeviceAccount();
        Valid(peer != a.AccountKeyId);
        CheckedDirectory(a.AccountKeyId);
        JsonElement? action = peer.StartsWith("grp-",StringComparison.Ordinal) ? GroupAction(peer,"message","") : null;
        var audience = action is null ? new[]{peer} : DeviceGroupStep(a.AccountKeyId,GroupLog(peer),action)
            .GetProperty("targets").EnumerateArray().Select(t=>t.GetString()!).ToArray();
        foreach (var key in audience)
            if (!a.PeerRosters.ContainsKey(key))
                await LookupMultiDeviceRosterCoreAsync(key, ct).ConfigureAwait(false);
        var targets = audience.SelectMany(k=>CheckedDirectory(k).GetProperty("devices").EnumerateArray()).ToArray();
        var id = action is null ? Guid.NewGuid().ToString("N") : Field(action.Value,"id");
        var now = MultiDeviceNow;
        var data = JsonSerializer.SerializeToUtf8Bytes(new { id, peer, action, text, time = now, file = file is null ? null : FileData(file) }, Json);
        Valid(targets.Length > 0 && (long)data.Length * targets.Length <= HistoryLimit);
        var counters = await ReserveMessageCountersCoreAsync(targets.Length, ct).ConfigureAwait(false);
        var children = new Dictionary<string,string>();
        for (var i = 0; i < targets.Length; i++)
        {
            var contact = targets[i].GetProperty("device_contact");
            var child = _native.EncryptOpaqueFile(RequireIdentity().IdentityJson, contact.GetRawText(), "sealed.json", PackageMime, data, counters[i]);
            children.Add(Field(contact,"key_id"), child.EnvelopeBase64);
        }
        var path = UniquePath(_paths.Sealed, $"account-{id}.envelope");
        await WriteNewFileAsync(path, SignedDeviceObject("device-seal-v1", children), ct).ConfigureAwait(false);
        await CommitSealedEnvelopeCoreAsync(new SealedEnvelopeRecord(id, peer, path, file is null ? "text" : "file", now), ct).ConfigureAwait(false);
        RaiseStateChanged();
        return path;
    }

    private async Task<EnvelopeImportResult> OpenDevicePackageAsync(Stream input, CancellationToken ct)
    {
        Valid(input.Length > 0 && input.Length <= HistoryLimit * 3L);
        var raw = new byte[checked((int)input.Length)];
        await input.ReadExactlyAsync(raw, ct).ConfigureAwait(false);
        await _gate.WaitAsync(ct).ConfigureAwait(false);
        try
        {
            var a = RequireMultiDeviceAccount();
            var (children, owner, device, contact) = CheckDeviceObject(raw, "device-seal-v1");
            var self = RequireIdentity();
            Valid(owner != a.AccountKeyId && children.TryGetProperty(self.KeyId, out _));
            var opened = _native.DecryptOpaquePayload(self.IdentityJson, contact, Field(children,self.KeyId));
            Valid(opened.Mime == PackageMime && opened.RecipientKeyId == self.KeyId && opened.SenderKeyId == device);
            var data = opened.PayloadBytes;
            var row = JsonSerializer.Deserialize<JsonElement>(data);
            var id = Field(row,"id");
            Valid(Regex.IsMatch(id,"^[0-9a-f]{32}$"));
            var conversation = owner;
            if (row.TryGetProperty("action",out var action) && action.ValueKind!=JsonValueKind.Null)
            {
                Valid(Field(action,"kind")=="message" && Field(action,"group")==Field(row,"peer"));
                CheckGroupAction(row,owner,id);
                conversation = Field(action,"group");
            }
            else Valid(Field(row,"peer")==a.AccountKeyId);
            var logical = owner + ":" + id;
            if (a.AppliedEvents.ContainsKey(logical)) throw new CryptographicException("该离线信封已拆封。");
            EnsureFreshCounter(device, opened.MessageCounter);
            var f = DecodeDeviceFile(row);
            var path = f is null ? null : UniquePath(_paths.Received, f.Name);
            var msg = new ChatMessageRecord(opened.EnvelopeId, conversation, MessageDirection.Incoming, owner,
                _state.RequireContact(owner).DisplayLabel, row.GetProperty("time").GetInt64(), opened.MessageCounter,
                Field(row,"text"), "", DeliveryState.Received, path, f?.Mime, f?.Name, LogicalMessageId:logical, IsRead:false);
            var snapshot = CaptureInboundStateSnapshotCore();
            try
            {
                if (path != null) await WriteNewFileAsync(path, f!.Data, ct).ConfigureAwait(false);
                _state.Messages.Add(msg);
                RecordReceivedCounter(device, opened.MessageCounter);
                a.AppliedEvents.Add(logical, DeviceHash(data));
                await PersistCoreAsync(ct).ConfigureAwait(false);
            }
            catch { RollbackInboundMutationCore(snapshot); throw; }
            RaiseStateChanged();
            return new(msg, false);
        }
        finally { _gate.Release(); }
    }

    // History is encrypted to the account root. Only business rows and logical
    // deduplication proofs move between devices, never keys, grants or outboxes.
    private string AutomaticHistoryPrefix()
    {
        var device = RequireIdentity();
        var owner = RequireMultiDeviceAccount().AccountKeyId;
        return "account-auto-" + LowerHash(Encoding.UTF8.GetBytes($"{owner}:{device.KeyId}"))[..24] + "-";
    }

    // Serialize the due check with the snapshot so overlapping wakeups cannot
    // rotate twice. Only the originating device's scheduled files are pruned.
    public async Task<string?> RunDueAccountBackupAsync(CancellationToken ct = default)
    {
        await _gate.WaitAsync(ct).ConfigureAwait(false);
        try
        {
            var settings = _state.Settings;
            if (!HasMultiDeviceAccount || settings.AutoBackupIntervalHours <= 0) return null;
            var now = DateTimeOffset.UtcNow;
            if (settings.AutoBackupLastAtUnixMs is > 0 &&
                now - DateTimeOffset.FromUnixTimeMilliseconds(settings.AutoBackupLastAtUnixMs.Value)
                    < TimeSpan.FromHours(settings.AutoBackupIntervalHours)) return null;

            var prefix = AutomaticHistoryPrefix();
            var path = await ExportDeviceHistoryCoreAsync(ct, prefix).ConfigureAwait(false);
            _state.Settings = settings with { AutoBackupLastAtUnixMs = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() };
            try { await PersistCoreAsync(ct).ConfigureAwait(false); }
            catch { _state.Settings = settings; throw; }
            var old = new DirectoryInfo(_paths.Backups).EnumerateFiles(prefix + "*.json")
                .Where(f => f.Name.StartsWith(prefix, StringComparison.Ordinal)
                    && Guid.TryParseExact(Path.GetFileNameWithoutExtension(f.Name)[prefix.Length..], "N", out _)
                    && !f.FullName.Equals(path, StringComparison.OrdinalIgnoreCase)
                    && !f.Attributes.HasFlag(FileAttributes.ReparsePoint))
                .OrderByDescending(f => f.LastWriteTimeUtc).ThenByDescending(f => f.Name, StringComparer.Ordinal)
                .Skip(Math.Max(1, settings.AutoBackupRetentionCount) - 1).ToArray();
            foreach (var file in old) file.Delete();
            return path;
        }
        finally { _gate.Release(); }
    }

    private async Task<string> ExportDeviceHistoryCoreAsync(CancellationToken ct, string prefix = "account-history-")
    {
        var a = RequireMultiDeviceAccount();
        CheckedDirectory(a.AccountKeyId);
        if (a.FileParts.Count != 0) throw new InvalidOperationException("存在未收齐的文件，请补收后再归档。");
        var rows = new List<object>();
        long total = 0;
        foreach (var m in _state.Messages.Where(m => !m.IsHidden))
        {
            Valid(m.LogicalMessageId != null && a.AppliedEvents.ContainsKey(m.LogicalMessageId));
            var file = m.AttachmentPath is null ? null :
                await ReadDeviceFileAsync(m.AttachmentPath, m.AttachmentMime ?? "application/octet-stream", ct).ConfigureAwait(false);
            total += file?.Data.Length ?? 0;
            Valid(total <= DeviceLimit);
            rows.Add(new { id = m.LogicalMessageId, peer = m.PeerKeyId,
                group = m.ConversationId.StartsWith("grp-",StringComparison.Ordinal) ? m.ConversationId : null, text = m.Text, time = m.CreatedAtUnixMs,
                read = m.IsRead, outgoing = m.Direction == MessageDirection.Outgoing,
                file = file is null ? null : FileData(file with { Name = m.AttachmentFileName ?? file.Name }) });
        }
        var data = JsonSerializer.SerializeToUtf8Bytes(new {
            version = 1, owner = a.AccountKeyId, rows,
            groups = _state.Groups.Select(g=>GroupLog(g.GroupId)).ToArray(),
            contacts = _state.Contacts.Select(c => new { contact = Wire(c.ContactJson), remark = c.Remark }),
            events = a.AppliedEvents.ToDictionary(x => x.Key, x => x.Value.ToLowerInvariant())
        }, Json);
        Valid(data.Length <= HistoryLimit);
        var counter = await ReserveMessageCounterCoreAsync(ct).ConfigureAwait(false);
        var encrypted = _native.EncryptOpaqueFile(RequireIdentity().IdentityJson, a.AccountContactJson, "history.json", HistoryMime, data, counter);
        var result = SignedDeviceObject("device-history-v1", new { wire = encrypted.EnvelopeBase64 });
        var path = UniquePath(_paths.Backups, $"{prefix}{Guid.NewGuid():N}.json");
        await WriteNewFileAsync(path, result, ct).ConfigureAwait(false);
        return path;
    }

    private async Task ImportDeviceHistoryAsync(string phrase, string path, CancellationToken ct)
    {
        await _gate.WaitAsync(ct).ConfigureAwait(false);
        try
        {
            var a = RequireMultiDeviceAccount();
            var root = _native.RecoverIdentity(a.AccountDisplayName, RecoveryPhrase.Parse(phrase));
            Valid(root.KeyId == a.AccountKeyId && new FileInfo(path).Length <= HistoryLimit * 3L);
            await EnsureMultiDeviceRosterCoreAsync(ct).ConfigureAwait(false);
            var (body, owner, device, contact) = CheckDeviceObject(await File.ReadAllBytesAsync(path, ct).ConfigureAwait(false), "device-history-v1");
            Valid(owner == root.KeyId);
            var opened = _native.DecryptOpaquePayload(root.IdentityJson, contact, Field(body,"wire"));
            Valid(opened.Mime == HistoryMime && opened.RecipientKeyId == owner && opened.SenderKeyId == device);
            var backup = JsonSerializer.Deserialize<JsonElement>(opened.PayloadBytes);
            Valid(Field(backup,"owner") == owner && backup.GetProperty("version").GetInt32() == 1);
            var events = backup.GetProperty("events").Deserialize<Dictionary<string,string>>()!;
            var snapshot = CaptureInboundStateSnapshotCore();
            try
            {
                foreach (var row in backup.GetProperty("contacts").EnumerateArray())
                {
                    var peer = _native.ParseContact(row.GetProperty("contact").GetRawText());
                    Valid(peer.KeyId != owner);
                    if (_state.Contacts.All(c => c.KeyId != peer.KeyId) && !a.ContactTombstones.ContainsKey(peer.KeyId))
                        _state.Contacts.Add(StoredContact.FromSummary(peer) with { Remark = row.GetProperty("remark").GetString() });
                }
                MergeDeviceGroups(backup);
                var ids = new HashSet<string>();
                foreach (var row in backup.GetProperty("rows").EnumerateArray())
                {
                    var id = Field(row,"id");
                    var peer = Field(row,"peer");
                    var outgoing = row.GetProperty("outgoing").GetBoolean();
                    var gid = row.TryGetProperty("group",out var group) ? group.GetString() : null;
                    Valid(gid==null ? peer!=owner : (peer==owner)==outgoing &&
                        _state.GroupMembers.Any(m=>m.GroupId==gid && m.KeyId==peer));
                    Valid(ids.Add(id) && events.ContainsKey(id) && Regex.IsMatch(peer, "^[0-9a-f]{32}$") &&
                        id.StartsWith((outgoing ? owner : peer) + ":", StringComparison.Ordinal));
                    var f = DecodeDeviceFile(row);
                    if (a.AppliedEvents.ContainsKey(id)) continue;
                    var file = f is null ? null : UniquePath(_paths.Received, f.Name);
                    var msg = new ChatMessageRecord(id, gid ?? peer, outgoing ? MessageDirection.Outgoing : MessageDirection.Incoming, peer,
                        _state.Contacts.FirstOrDefault(c => c.KeyId == peer)?.DisplayLabel ?? peer, row.GetProperty("time").GetInt64(),
                        0, Field(row,"text"), "", outgoing ? DeliveryState.Sent : DeliveryState.Received,
                        file, f?.Mime, f?.Name, LogicalMessageId:id, IsRead:outgoing || row.GetProperty("read").GetBoolean());
                    if (file != null) await WriteNewFileAsync(file, f!.Data, ct).ConfigureAwait(false);
                    _state.Messages.Add(msg);
                }
                foreach (var (id, value) in events)
                {
                    Valid(Regex.IsMatch(value,"^[a-f0-9]{64}$") &&
                          (!a.AppliedEvents.TryGetValue(id, out var old) || old == value.ToUpperInvariant()));
                    a.AppliedEvents[id] = value.ToUpperInvariant();
                }
                await PersistCoreAsync(ct).ConfigureAwait(false);
            }
            catch { RollbackInboundMutationCore(snapshot); throw; }
        }
        finally { _gate.Release(); }
        RaiseStateChanged();
    }
}
