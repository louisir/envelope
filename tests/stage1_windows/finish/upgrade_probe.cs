// Compiled twice in two private source trees. No production configuration.
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Models;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;
using Envelope.Windows.Core.Security;

static void Check(bool value, string message)
{
    if (!value) throw new InvalidOperationException(message);
}
static string Hash(string value) => Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(value)));

#if CURRENT
EnvelopeP2pTransport.LoopbackOnlyForVerification = true;
#endif
var root = Path.GetFullPath(args[0]);
Check(Path.GetFileName(root).StartsWith("Envelope-Migration-", StringComparison.Ordinal)
      && Path.GetDirectoryName(root) == Path.TrimEndingDirectorySeparator(Path.GetTempPath()), "isolated path");
var stage = args[1];
var paths = new EnvelopePaths(Path.Combine(root, "profile"), Path.Combine(root, "local"));
paths.EnsureCreated();
var native = new EnvelopeNativeClient();
using var vault = new WindowsSecureStore(Path.Combine(root,"vault"));
var store = new SecureClientStateStore(vault);
await using var client = new EnvelopeClientEngine(native, store, paths, new DiagnosticLogService(paths.Logs));
Check(!client.UsesHaRelay, "no deployment trust allowed");
await client.InitializeAsync();
var state = client.State;
Check(string.IsNullOrEmpty(state.Settings.SyncServiceUrl), "no server");
var phrase = RecoveryPhrase.Parse(string.Join(" ", Enumerable.Repeat("abandon",23).Append("art")));
var peer = native.RecoverIdentity("Peer", phrase);
var card = native.ContactFromIdentity(peer.IdentityJson);
var baseline = Path.Combine(root,"baseline.json");

if (stage=="seed")
{
    Check(state.Identity==null && !File.Exists(baseline),"fresh");
    await client.RestoreIdentityAsync("Older",native.GenerateRecoveryPhrase().Value,replaceExisting:false);
    await client.ImportHumanVerifiedContactAsync(card,"旧联系人");
    var other = native.RecoverIdentity("Second",native.GenerateRecoveryPhrase());
    await client.ImportContactAsync(native.ContactFromIdentity(other.IdentityJson),"second");
    foreach (var policy in new[] { GroupPolicy.Normal, GroupPolicy.Verified, GroupPolicy.Consensus })
        await client.CreateGroupAsync("test-"+policy,policy,[peer.KeyId,other.KeyId]);
    var incoming = native.EncryptOpaqueText(peer.IdentityJson,client.ExportOwnContactJson(),"未读记录",1);
    await client.ImportEnvelopeAsync(incoming.EnvelopeBase64,peer.KeyId);
    await client.SendTextAsync(peer.KeyId,"旧版待发");
    var backup = await client.ExportLocalBackupAsync();
    Check(File.Exists(backup),"backup");
    Console.WriteLine("Backup SHA256 "+Hash(await File.ReadAllTextAsync(backup)));
}
state = await store.LoadAsync();
var original = state.Messages.Single(m=>m.Text=="未读记录");
var queued = state.Messages.Single(m=>m.Text=="旧版待发");
var pending = state.PendingEnvelopes.Single(p=>p.EnvelopeId==queued.EnvelopeId);
Check(!original.IsRead && original.Direction==MessageDirection.Incoming &&
    state.Contacts.Count==2 && state.Contacts.Single(c=>c.KeyId==peer.KeyId).Remark=="旧联系人" &&
    state.Groups.Count==3 && state.GroupMembers.Count==9 && state.GroupEvents.Count==3 &&
    state.PendingEnvelopes.Count==7,"old records");
Check(native.DecryptOpaqueText(peer.IdentityJson,client.ExportOwnContactJson(),pending.EnvelopeBase64).Text=="旧版待发",
    "original pending bytes");
var marker = JsonSerializer.Serialize(new {
    account=Hash(state.Identity!.KeyId), state.DeviceId, state.CounterNamespace,
    contacts=state.Contacts.Select(c=>new {key=Hash(c.KeyId),name=Hash(c.Remark??""),c.HumanVerified}).OrderBy(c=>c.key),
    groups=state.Groups.Select(g=>new {g.GroupId,g.Policy,g.Epoch}).OrderBy(g=>g.GroupId),
    events=state.GroupEvents.Select(g=>Hash(g.PayloadJson)).Order(),
    members=state.GroupMembers.Select(m=>Hash(m.GroupId+m.KeyId+m.Status)).Order(),
    old=Hash(original.EnvelopeId+original.Text), original.IsRead,
    items=state.PendingEnvelopes.Select(p=>Hash(p.EnvelopeId+p.RecipientKeyId+p.EnvelopeBase64)).Order()
});
if (stage=="seed") await File.WriteAllTextAsync(baseline,marker);
else Check(marker==await File.ReadAllTextAsync(baseline),"old/new diff");
if (stage=="upgrade")
{
    var fresh = native.EncryptOpaqueText(peer.IdentityJson,client.ExportOwnContactJson(),"升级后收到",2);
    await client.ImportEnvelopeAsync(fresh.EnvelopeBase64,peer.KeyId);
}
if (stage=="upgrade" || stage=="reopen")
    Check((await store.LoadAsync()).Messages.Count(m=>m.Text=="升级后收到")==1,"new receive");
Console.WriteLine($"[PASS] {stage} schema={state.SchemaVersion} pending={state.PendingEnvelopes.Count} digest={Hash(marker)}");

#if CURRENT
if (stage=="retry")
{
    var endpoint = new EnvelopePaths(Path.Combine(root,"peer-profile"),Path.Combine(root,"peer-local"));
    endpoint.EnsureCreated();
    using var peerVault = new WindowsSecureStore(Path.Combine(root,"peer-vault"));
    var peerStore = new SecureClientStateStore(peerVault);
    await using var receiver = new EnvelopeClientEngine(native,peerStore,endpoint,new DiagnosticLogService(endpoint.Logs));
    await receiver.InitializeAsync();
    Check(!receiver.UsesHaRelay && string.IsNullOrEmpty(receiver.State.Settings.SyncServiceUrl),"peer isolated");
    if (!receiver.HasIdentity)
    {
        await receiver.RestoreIdentityAsync("Peer",phrase.Value,replaceExisting:false);
        await receiver.ImportContactAsync(client.ExportOwnContactJson(),"test");
    }
    var route = await receiver.EnsureP2pListeningAsync();
    var index = client.State.Contacts.FindIndex(c=>c.KeyId==peer.KeyId);
    var live = client.State.Contacts[index];
    client.State.Contacts[index] = live with { P2pTicket=route.Ticket, DeviceId=receiver.State.DeviceId };
    var delayed = (pending.NextAttemptAtUnixMs??0)-DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
    Check(delayed<=120000,"pending not yet due");
    if (delayed>=0) await Task.Delay((int)delayed+100);
    var retried = await client.RetryPendingAutomaticallyAsync();
    var delivered = await peerStore.LoadAsync();
    Check(delivered.Messages.Count(m=>m.Text=="旧版待发" && m.EnvelopeId==pending.EnvelopeId)==1,
        $"expected one original on peer, completed={retried}");
    Check(delivered.Groups.Count==3 && retried==4,"three invitations and one text");
    await client.RetryPendingAutomaticallyAsync();
    await client.SendTextAsync(peer.KeyId,"后续新消息");
    var latest = await peerStore.LoadAsync();
    Check(latest.Messages.Count(m=>m.Text=="旧版待发")==1 && latest.Messages.Count(m=>m.Text=="后续新消息")==1 &&
        latest.Groups.Count==3,"duplicate or lost follow-up");
    Check((await store.LoadAsync()).PendingEnvelopes.Where(x=>x.RecipientKeyId!=peer.KeyId)
        .All(x=>x.DeliveryState!=DeliveryState.Delivered),"offline party");
    Console.WriteLine("[PASS] Automatic retry via loopback TCP, three invitations, old text exactly once and fresh follow-up");
}
#endif
