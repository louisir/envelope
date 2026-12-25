using System.Text.Json;
using System.Text.Json.Nodes;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Models;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;
using Envelope.Windows.Core.Security;

internal static partial class Program
{
    static WindowsClientState Member(JsonElement cfg,EnvelopeNativeClient native)
    {
        var data=cfg.GetProperty("member");
        var now=DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var root=data.GetProperty("root_contact");
        var peer=data.GetProperty("peer_contact");
        var me=native.ParseContact(root.GetRawText());
        var other=native.ParseContact(peer.GetRawText());
        var id=data.GetProperty("device_identity").GetRawText();
        var key=native.ParseContact(native.ContactFromIdentity(id)).KeyId;
        var cert=data.GetProperty("certificate");
        var roster=data.GetProperty("roster");
        var theirs=data.GetProperty("peer_roster");
        foreach(var pair in new[] { (root,roster),(peer,theirs) })
            native.MultiDevice(JsonSerializer.Serialize(new { op="verify_roster", roster=pair.Item2,
                expected_root_contact=pair.Item1,min_roster_version=1, now_unix_ms=now }));
        var device=cert.GetProperty("device_id").GetString()!;
        Check(device==cfg.GetProperty("label").GetString() && me.KeyId!=other.KeyId &&
            key==cert.GetProperty("device_contact").GetProperty("key_id").GetString() &&
            roster.GetProperty("devices").EnumerateArray().Any(item =>
                JsonNode.DeepEquals(JsonNode.Parse(item.GetRawText()),JsonNode.Parse(cert.GetRawText()))),"membership");
        var account=new MultiDeviceAccountState {
            AccountContactJson=me.ContactJson,AccountKeyId=me.KeyId,AccountDisplayName=me.DisplayName,
            OwnRosterJson=roster.GetRawText(),OwnRosterObjectVersion="1",RosterPublished=true
        };
        account.RosterVersions[me.KeyId]=1;
        account.RosterVersions[other.KeyId]=1;
        account.PeerRosters[other.KeyId]=theirs.GetRawText();
        var state=new WindowsClientState {
            DeviceId=device,Identity=new(id,key,me.DisplayName,now),MultiDeviceAccount=account,
            Settings=new(AutoSyncEnabled:false,AutoBackupIntervalHours:0),
            Contacts=[StoredContact.FromSummary(other)]
        };
        state.Validate();
        return state;
    }

    static object Inspect(WindowsClientState state)
    {
        var msg=state.Messages.Single();
        Check(!msg.IsHidden && state.MailboxQuarantine.Count==0 && state.DeferredMailboxEnvelopes.Count==0 &&
            state.Contacts.Single().KeyId==msg.PeerKeyId,"unexpected message");
        return new { count=1,logical=msg.LogicalMessageId,direction=msg.Direction.ToString().ToLowerInvariant(),
            peer=msg.PeerKeyId,self=state.Identity!.KeyId,account=state.MultiDeviceAccount!.AccountKeyId,
            body=Hash(msg.Text),display=msg.DeliveryState.ToString(),
            acks=state.RecipientResultOutbox.Select(a=>a.SignedResultJson).ToArray(),
            children=state.PendingEnvelopes.Select(c=>new {
                binding=EnvelopeHaProtocol.Binding(c),logical=c.LogicalMessageId,
                storage=c.Ha!.StorageState.ToString(),delivery=c.Ha.DeliveryState.ToString(),
                retained=c.EnvelopeBase64.Length>0,result=c.Ha.RecipientResultJson
            }).ToArray() };
    }

    static async Task Multiple(JsonElement cfg, WindowsClientState state,EnvelopeNativeClient native,
        EnvelopePaths paths,SecureClientStateStore store,DiagnosticLogService diagnostics)
    {
        string Field(string key)=>cfg.GetProperty(key).GetString()!;
        var mode=Field("mode");
        var identity=state.Identity!;
        var cluster=Field("cluster");
        Check(cluster.StartsWith("lab-tcp-") && state.DeviceId==Field("label"),"isolated member");
        var trust=new HaDeploymentTrust(Field("admin"),["https://127.0.0.1:1/"],cluster);
        using var http=new HttpClient(new LabHttp(cfg)){Timeout=TimeSpan.FromSeconds(12)};
        await using var engine=new EnvelopeClientEngine(native,new Observed(store),paths,diagnostics,null,trust,http);
        await engine.InitializeAsync();
        if(mode=="listen")
        {
            string? cached=null;
            var port=0;
            if(identity.KeyId==Field("primary"))
            {
                port=(await engine.EnsureP2pListeningAsync()).Port;
                string Advertise(string field) => native.CreateDeviceEndpointUpdate(identity.IdentityJson,state.DeviceId,
                    Ticket(cfg,state.DeviceId,field),Guid.NewGuid().ToString("N"),1).EndpointJson;
                cached=Advertise("direct");
                if(Field("case")!="direct")
                {
                    using var relay=new EnvelopeHaServerClient(native,trust,null,null,(_,_,_)=>Task.CompletedTask,http);
                    var response=await relay.SendAsync("v2/devices/register","register_route",new {
                        owner_contact=EnvelopeHaProtocol.Element(native.ContactFromIdentity(identity.IdentityJson)),
                        endpoint=EnvelopeHaProtocol.Element(Advertise("route")),expected_version="0"
                    },identity.IdentityJson,identity.KeyId,Guid.NewGuid().ToString("N"));
                    Check(EnvelopeHaProtocol.Element(response).GetProperty("status").GetString()=="replicated","route");
                }
            }
            Emit(new {listening=port,cached});
            var cmd=Read();
            if(cmd=="pull")Emit(new {pulled=await engine.SynchronizeAutomaticallyAsync()});
            else Check(cmd=="stop","listener command");
            Emit(new {multi=Inspect(await store.LoadAsync())});
            return;
        }
        if(mode=="send")
        {
            var text=Field("text");
            Check(text=="D1-"+Field("name"),"text");
            engine.RememberDeviceEndpoint(Field("primary"),EnvelopeHaProtocol.Element(Field("cached")));
            await engine.SendTextAsync(state.Contacts.Single().KeyId,text);
        }
        else
        {
            Check(mode=="resume" && state.Messages.Single().LogicalMessageId==Field("original"),"resume");
            Emit(new {prior=Inspect(state)});
            var pending=state.PendingEnvelopes.Single(c=>c.RecipientKeyId==Field("primary"));
            Check(pending.Ha?.DeliveryState==HaDeliveryState.Pending && pending.EnvelopeBase64.Length>0,"retry");
            var wait=Math.Max(0,(pending.NextAttemptAtUnixMs??0)-DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()+300);
            Check(wait<=35000,"retry delay");
            await Task.Delay((int)wait);
            await engine.SynchronizeAutomaticallyAsync();
        }
        Emit(new {sentState=Inspect(await store.LoadAsync())});
        if(Read()=="poll")
        {
            await engine.SynchronizeAutomaticallyAsync();
            Emit(new {multi=Inspect(await store.LoadAsync())});
        }
    }
}
