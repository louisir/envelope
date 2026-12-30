using System.Text;
using System.Text.Json;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Models;

namespace Envelope.Windows.Core.Application;

public sealed partial class EnvelopeClientEngine
{
    private const string GroupDeviceKind = "account_group_v1";
    private JsonElement[] GroupLog(string id) => _state.GroupEvents
        .Where(e => e.GroupId == id && e.Type == GroupDeviceKind)
        .OrderBy(e => e.GroupEpoch).Select(e => Wire(e.PayloadJson)).ToArray();

    private JsonElement DeviceGroupStep(string actor, JsonElement[] log, JsonElement? action = null) =>
        MultiDeviceCommand(new { op = "group_step", me = RequireMultiDeviceAccount().AccountKeyId,
            actor, log, action, now_unix_ms = MultiDeviceNow });

    private JsonElement GroupAction(string gid, string kind, string value, string[]? users = null, string policy = "")
    {
        var me = RequireMultiDeviceAccount().AccountKeyId;
        var group = _state.Groups.FirstOrDefault(g => g.GroupId == gid);
        if (kind == "message" && group?.Policy == GroupPolicy.Verified)
            users = _state.GroupMembers.Where(m => m.GroupId == gid && m.KeyId != me && m.IsActive &&
                m.TrustState == GroupTrustState.Verified).Select(m => m.KeyId).ToArray();
        return JsonSerializer.SerializeToElement(new { id = Guid.NewGuid().ToString("N"), group = gid, actor = me,
            kind, value, policy, users = users ?? [], epoch = group?.Epoch ?? 0, time = MultiDeviceNow }, Json);
    }

    private JsonElement CheckGroupAction(JsonElement payload, string actor, string id)
    {
        var a = payload.GetProperty("action");
        Valid(Field(a,"id") == id);
        var gid = Field(a,"group");
        var log = GroupLog(gid);
        if (log.Length == 0 && Field(a,"kind")=="invite")
        {
            Valid(a.GetProperty("users").EnumerateArray().Any(k => k.GetString()==RequireMultiDeviceAccount().AccountKeyId));
            log = payload.GetProperty("prior").EnumerateArray().ToArray();
        }
        return DeviceGroupStep(actor, log, a);
    }

    private void SaveDeviceGroup(JsonElement result)
    {
        var state = result.GetProperty("state");
        var gid = Field(state,"group");
        var account = RequireMultiDeviceAccount();
        var owner = Field(state,"owner");
        var epoch = state.GetProperty("epoch").GetInt64();
        var time = state.GetProperty("updated").GetInt64();
        var policy = Enum.Parse<GroupPolicy>(Field(state,"policy"), true);
        var group = new GroupRecord(gid, Field(state,"name"), owner, policy, epoch,
            state.GetProperty("created").GetInt64(), time, Field(state,"avatar"),state.GetProperty("active").GetBoolean());
        var members = new List<GroupMemberRecord>();
        foreach (var entry in state.GetProperty("members").EnumerateObject())
        {
            var k = entry.Name;
            var old = _state.GroupMembers.FirstOrDefault(m => m.GroupId == gid && m.KeyId == k);
            var contact = _state.Contacts.FirstOrDefault(c => c.KeyId == k);
            var self = k == account.AccountKeyId;
            var status = Enum.Parse<GroupMemberStatus>(entry.Value.GetString()!, true);
            var trust = self ? GroupTrustState.Verified : policy == GroupPolicy.Consensus ?
                (status == GroupMemberStatus.Active ? GroupTrustState.ConsensusAdmitted : GroupTrustState.ConsensusPending)
                : old?.TrustState ?? GroupTrustState.Unverified;
            members.Add(new(gid, k, self ? account.AccountDisplayName : contact?.DisplayLabel ?? old?.DisplayName ?? k,
                self ? account.AccountContactJson : contact?.ContactJson ?? old?.ContactJson ?? "",
                owner == k ? GroupRole.Owner : GroupRole.Member, status, trust, time, k == owner ? null : owner,
                status == GroupMemberStatus.Active ? old?.JoinedAtUnixMs ?? time : null));
        }
        ReplaceGroupAndMembers(group,members);
        _state.GroupEvents.RemoveAll(e => e.GroupId == gid && e.Type == GroupDeviceKind);
        foreach (var a in result.GetProperty("log").EnumerateArray())
            _state.GroupEvents.Add(new(Field(a,"id"), gid, GroupDeviceKind, Field(a,"actor"),
                a.GetProperty("epoch").GetInt64()+1, a.GetProperty("time").GetInt64(), a.GetRawText()));
    }

    private void MergeDeviceGroups(JsonElement backup)
    {
        if (!backup.TryGetProperty("groups",out var groups)) return;
        var seen = new HashSet<string>();
        foreach (var list in groups.EnumerateArray())
        {
            var log = list.EnumerateArray().ToArray();
            var step = DeviceGroupStep(RequireMultiDeviceAccount().AccountKeyId,log);
            var gid = Field(step.GetProperty("state"),"group");
            Valid(seen.Add(gid));
            var old = GroupLog(gid);
            Valid(old.Zip(log).All(pair => JsonElementDeepEquals(pair.First,pair.Second)));
            if (log.Length > old.Length) SaveDeviceGroup(step);
        }
    }

    private async Task<GroupOperationResult> ChangeDeviceGroupAsync(string gid, string kind, CancellationToken ct,
        string value = "", string[]? users = null, string policy = "")
    {
        await SendGroupEventCoreAsync(GroupAction(gid,kind,value,users,policy),"",null,ct).ConfigureAwait(false);
        return new(_state.RequireGroup(gid), ["已按账户设备分别暂存群控制事件。"]);
    }

    private async Task<ChatMessageRecord> SendGroupEventCoreAsync(JsonElement action, string text, DeviceFile? file, CancellationToken ct)
    {
        var me = RequireMultiDeviceAccount().AccountKeyId;
        var gid = Field(action,"group");
        var id = Field(action,"id");
        var logical = me + ":" + id;
        var log = GroupLog(gid);
        var step = DeviceGroupStep(me,log,action);
        var chat = Field(action,"kind")=="message";
        var payload = new { action, text, file = file == null ? null : FileData(file),
            prior = Field(action,"kind")=="invite" ? log : null };
        await EnsureMultiDeviceRosterCoreAsync(ct).ConfigureAwait(false);
        var own = CheckedDirectory(me);
        var cert = OwnDeviceCertificateCore();
        var targets = new List<(JsonElement eventValue,JsonElement roster,JsonElement cert)>();
        var selfEvent = MultiDeviceEventCore(GroupDeviceKind,id,me,payload);
        foreach (var key in step.GetProperty("targets").EnumerateArray().Select(k => k.GetString()!).Append(me))
        {
            var roster = key == me ? own : await LookupMultiDeviceRosterCoreAsync(key,ct).ConfigureAwait(false);
            var evt = key == me ? selfEvent : MultiDeviceEventCore(GroupDeviceKind,id,key,payload);
            var devices = roster.GetProperty("devices").EnumerateArray().ToArray();
            Valid(devices.Length>0);
            foreach (var target in devices)
                if (Field(target.GetProperty("device_contact"),"key_id") != RequireIdentity().KeyId)
                    targets.Add((evt,roster,target));
        }
        Valid(targets.Count>0);
        var counters = await ReserveMessageCountersCoreAsync(targets.Count,ct).ConfigureAwait(false);
        var work = new List<OutboundWorkItem>();
        long total = 0;
        foreach (var t in targets)
        {
            var sealedEvent = SealMultiDeviceCore(t.eventValue,cert,own,t.cert,t.roster,counters[work.Count]);
            var peer = _native.ParseContact(t.cert.GetProperty("device_contact").GetRawText());
            var body = Field(sealedEvent,"envelope_b64");
            total += body.Length;
            Valid(total <= 256L*1024*1024);
            work.Add(new(StoredContact.FromSummary(peer),Field(sealedEvent,"envelope_id"),body,logical,work.Count,targets.Count,
                Field(t.eventValue,"recipient_account_id"),BindDevicePair(cert,t.cert)));
        }
        var account = RequireMultiDeviceAccount();
        var snapshot = CaptureGroupMutationSnapshot();
        var path = file == null ? null : UniquePath(_paths.Received,file.Name);
        var message = new ChatMessageRecord(work[0].EnvelopeId,gid,MessageDirection.Outgoing,me,account.AccountDisplayName,
            action.GetProperty("time").GetInt64(), counters[0],text,"",DeliveryState.Pending,path,file?.Mime,file?.Name,
            IsHidden:!chat,LogicalMessageId:logical,IsRead:true);
        var written = false;
        try
        {
            if (path!=null) { await WriteNewFileAsync(path,file!.Data,ct).ConfigureAwait(false); written=true; }
            if (!chat) SaveDeviceGroup(step);
            account.AppliedEvents.Add(logical,DeviceHash(Encoding.UTF8.GetBytes(CanonicalJson(selfEvent))));
            await StageOutboundBatchCoreAsync(work,ct,chat ? message : null).ConfigureAwait(false);
        }
        catch
        {
            RestoreGroupMutationSnapshot(snapshot);
            account.AppliedEvents.Remove(logical);
            if (written) DeleteManagedFileOrThrow(path!,_paths.Received);
            throw;
        }
        RaiseStateChanged();
        foreach (var item in work)
            await DeliverHaEnvelopeCoreAsync(item.Contact,item.EnvelopeId,ct).ConfigureAwait(false);
        return chat ? _state.Messages.Single(m => m.LogicalMessageId==logical) : message;
    }

    private async Task<EnvelopeImportResult> ReceiveGroupDeviceCoreAsync(JsonElement opened, JsonElement evt, string sender,
        string opaque,string hash,bool duplicate,bool apply,CancellationToken ct)
    {
        var account = RequireMultiDeviceAccount();
        var actor = Field(evt,"sender_account_id");
        var own = actor==account.AccountKeyId;
        Valid(Field(evt,"recipient_account_id")==account.AccountKeyId);
        var logical = MultiDeviceLogicalId(evt);
        var eid = Field(opened,"envelope_id");
        var counter = opened.GetProperty("message_counter").GetUInt64();
        var payload = evt.GetProperty("payload");
        var action = payload.GetProperty("action");
        var chat = Field(action,"kind")=="message";
        DeviceFile? file = null;
        string? path = null;
        if (!duplicate)
        {
            var step = CheckGroupAction(payload,actor,Field(evt,"logical_message_id"));
            if (chat)
            {
                Valid(!string.IsNullOrWhiteSpace(Field(payload,"text")));
                file = DecodeDeviceFile(payload);
                if (file!=null)
                {
                    path = UniquePath(_paths.Received,file.Name);
                    await WriteNewFileAsync(path,file.Data,ct).ConfigureAwait(false);
                }
            }
            else SaveDeviceGroup(step);
            account.AppliedEvents.Add(logical,hash);
        }
        var msg = new ChatMessageRecord(eid,Field(action,"group"),own?MessageDirection.Outgoing:MessageDirection.Incoming,
            actor,own?account.AccountDisplayName:_state.RequireContact(actor).DisplayLabel,action.GetProperty("time").GetInt64(),
            counter, Field(payload,"text"),"",own?DeliveryState.Sent:DeliveryState.Received,path,file?.Mime,file?.Name,
            IsHidden:!chat,LogicalMessageId:logical,IsRead:own||!chat||account.EarlyReadIds.Remove(logical));
        if (!duplicate && chat) _state.Messages.Add(msg);
        if (apply)
        {
            RecordReceivedCounter(sender,counter);
            StageRecipientResultCore(sender,RequireIdentity().KeyId,eid,opaque,msg,null);
        }
        return new(msg,duplicate);
    }
}

