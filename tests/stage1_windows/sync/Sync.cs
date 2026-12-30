using System.Text.Json;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;
using Envelope.Windows.Core.Security;
using Envelope.Windows.Services;

internal static partial class Program
{
    static async Task DeviceSync(JsonElement cfg,EnvelopeNativeClient native, EnvelopePaths paths,
        SecureClientStateStore store)
    {
        var cluster=cfg.GetProperty("cluster").GetString()!;
        Check(cluster.StartsWith("lab-tcp-"),"isolated lab");
        var trust=new HaDeploymentTrust(cfg.GetProperty("admin").GetString()!,["https://127.0.0.1:1/"],cluster);
        var handler=new LabHttp(cfg);
        using var http=new HttpClient(handler){Timeout=TimeSpan.FromSeconds(15)};
        var diagnostics=new DiagnosticLogService(paths.Logs);
        if (cfg.GetProperty("fresh").GetBoolean())
        {
            var state=await store.LoadAsync();
            Check(state.Identity==null && state.PendingDeviceLink==null && state.Messages.Count==0,"clean lab");
            state.Settings=state.Settings with {AutoSyncEnabled=false,AutoBackupIntervalHours=0};
            await store.SaveAsync(state);
        }
        await using var engine=new EnvelopeClientEngine(native,store,paths,diagnostics,null,trust,http);
        await engine.InitializeAsync();
        Emit(new {ready=true,bound=engine.State.MultiDeviceAccount!=null});
        var timer=new System.Diagnostics.Stopwatch();
        int initial=0;
        for(int i=0;i<550;i++)
        {
            var line=Read();
            if (line=="stop") return;
            var q=JsonSerializer.Deserialize<JsonElement>(line);
            string Arg(string key)=>q.GetProperty(key).GetString()!;
            var action=Arg("op");
            var reply=new Dictionary<string,object?> {["seq"]=i};
            switch(action)
            {
                case "root":
                    if(q.TryGetProperty("history",out _)){
                        await RunHistory(action,cfg,q,reply,engine,native,paths);
                        break;
                    }
                    await engine.CreateMultiDeviceAccountAsync("D3 Windows");
                    await engine.SynchronizeAsync();
                    break;
                case "request":
                    reply["request"]=EnvelopeHaProtocol.Element(await engine.CreateDeviceLinkRequestAsync());
                    break;
                case "approve":
                    reply["approval"]=EnvelopeHaProtocol.Element(await engine.ApproveDeviceLinkAsync(
                        q.GetProperty("request").GetRawText(),Arg("challenge")));
                    break;
                case "complete": await engine.CompleteDeviceLinkAsync(q.GetProperty("approval").GetRawText()); break;
                case "revoke": await engine.RevokeAccountDeviceAsync(Arg("device")); break;
                case "add": await engine.ImportContactAsync(q.GetProperty("contact").GetRawText(),Arg("remark")); break;
                case "edit": await engine.UpdateContactRemarkAsync(Arg("key"),Arg("remark")); break;
                case "delete": await engine.DeleteContactAsync(Arg("key")); break;
                case "read":
                    var msg=engine.State.Messages.First(x=>x.PeerKeyId==Arg("key") && x.Direction==MessageDirection.Incoming && !x.IsRead);
                    reply["changed"]=await engine.MarkConversationReadAsync(msg.ConversationId);
                    break;
                case "text":
                    foreach(var text in q.GetProperty("texts").EnumerateArray())
                        await engine.SendTextAsync(Arg("key"),text.GetString()!);
                    break;
                case "blocked":
                    var id=engine.State.Identity!;
                    using(var client=new EnvelopeHaServerClient(native,trust,null,null,(_,_,_)=>Task.CompletedTask,http))
                    {
                        try
                        {
                            await client.SendAsync($"v2/mailbox/{Uri.EscapeDataString(id.KeyId)}/pull","pull_mailbox",
                                new {limit=50,cursor=(string?)null},id.IdentityJson,id.KeyId,Guid.NewGuid().ToString("N"));
                        }
                        catch(EnvelopeHaServerException err) {reply["denied"]=err.Code;reply["reason"]=err.Reason;}
                    }
                    break;
                case "pull": case "poll": case "manual": case "pause":
                    using (var stop=new CancellationTokenSource())
                    {
                        if(q.TryGetProperty("measure",out var m) && m.GetBoolean())
                        {
                            initial=engine.State.Messages.Count;
                            timer.Restart();
                        }
                        if(timer.IsRunning) handler.BeforePage=() =>
                        {
                            var committed=engine.State.Messages.Count-initial;
                            Emit(new {committed,elapsed_ms=timer.ElapsedMilliseconds});
                            if(action=="pause" && committed>0)
                            {
                                stop.Cancel();
                                stop.Token.ThrowIfCancellationRequested();
                            }
                        };
                        try
                        {
                            reply["sync"]=action=="manual" ? await engine.SynchronizeAsync(stop.Token)
                                : await engine.SynchronizeAutomaticallyAsync(stop.Token);
                        }
                        catch(OperationCanceledException) when (action=="pause" && stop.IsCancellationRequested)
                        {
                            reply["paused"]=true;
                        }
                        finally {handler.BeforePage=null;}
                    }
                    break;
                case "state":break;
                default:await RunHistory(action,cfg,q,reply,engine,native,paths);break;
            }
            if(action is "add" or "edit" or "delete" or "read")
                await engine.SynchronizeAsync();
            // Always verify a fresh read, independently of the engine's state.
            var s=await store.LoadAsync();
            if(timer.IsRunning) reply["checkpoint"]=new {committed=s.Messages.Count-initial,
                elapsed_ms=timer.ElapsedMilliseconds,cursor=s.HaMailboxCursor};
            var a=s.MultiDeviceAccount;
            Check(s.MailboxQuarantine.Count==0 && s.DeferredMailboxEnvelopes.Count==0,"quarantined");
            if(a!=null)
            {
                var roster=EnvelopeHaProtocol.Element(a.OwnRosterJson);
                reply["account"]=a.AccountKeyId;
                reply["key"]=s.Identity!.KeyId;
                reply["device"]=s.DeviceId;
                reply["primary"]=a.RootIdentityJson!=null;
                reply["bound"]=true;
                reply["version"]=roster.GetProperty("roster_version");
                if(q.TryGetProperty("detail",out var detail) && detail.GetBoolean())reply["roster"]=roster;
            }
            reply["contacts"]=s.Contacts.ToDictionary(x=>x.KeyId,x=>x.Remark);
            reply["messages"]=s.Messages.Where(x=>!x.IsHidden).Select(x=>new object[]{x.Text,x.Direction.ToString().ToLowerInvariant(),x.IsRead,x.EnvelopeId});
            reply["sent"]=s.PendingEnvelopes.ToDictionary(x=>x.EnvelopeId,x=>new[]{
                x.RecipientKeyId,x.Ha?.StorageState.ToString().ToLowerInvariant(),x.Ha?.DeliveryState.ToString().ToLowerInvariant()});
            reply["received"]=s.RecipientResultOutbox.Select(x=>x.EnvelopeId);
            Emit(new {reply});
        }
    }
}
