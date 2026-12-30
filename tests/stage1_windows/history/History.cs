using System.Text.Json;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Security;

internal static partial class Program
{
    static object HistoryRows(WindowsClientState s) => s.Messages.Where(m=>!m.IsHidden).Select(m=>new {
        id=m.LogicalMessageId,peer=m.PeerKeyId,conversation=m.ConversationId,direction=m.Direction.ToString().ToLowerInvariant(),read=m.IsRead,text=m.Text,
        hash=m.AttachmentPath==null?null:Hash5(File.ReadAllBytes(m.AttachmentPath)),
        size=m.AttachmentPath==null?(long?)null:new FileInfo(m.AttachmentPath).Length
    }).ToArray();

    static async Task RunHistory(string op,JsonElement cfg,JsonElement q,Dictionary<string,object?> r,
        EnvelopeClientEngine engine,EnvelopeNativeClient native,EnvelopePaths paths)
    {
        string Arg(string key)=>q.GetProperty(key).GetString()!;
        var root=cfg.GetProperty("name").GetString()!;
        string Temp(string ext)=>Path.Combine(paths.Cache,Guid.NewGuid().ToString("N")+ext);
        async Task<string> Words(){
            var name=q.TryGetProperty("prior",out var old)?old.GetString()!:root;
            Check(Guid.TryParseExact(name,"N",out _),"prior profile");
            using var vault=new WindowsSecureStore(Path.Combine(AppContext.BaseDirectory,name,"recovery"));
            return (await vault.ReadRecoveryPhraseAsync())!.Value;
        }
        if(op=="root"){
            var created=q.TryGetProperty("prior",out _)
                ?await engine.RestoreMultiDeviceAccountAsync("D3 Windows",await Words(),false)
                :await engine.CreateMultiDeviceAccountAsync("D3 Windows");
            using var vault=new WindowsSecureStore(Path.Combine(AppContext.BaseDirectory,root,"recovery"));
            await vault.SaveRecoveryPhraseAsync(created.RecoveryPhrase);
            await engine.SynchronizeAsync();
            return;
        }
        if(op=="group"){
            var id=q.TryGetProperty("gid",out var gid)?gid.GetString()!:"";
            var v=q.TryGetProperty("value",out var value)?value.GetString()!:"";
            var users=q.TryGetProperty("users",out var ids)?ids.EnumerateArray().Select(k=>k.GetString()!).ToArray():Array.Empty<string>();
            var kind=Arg("kind");
            var file=Temp(" 历史.bin");
            try {
                if(kind is "file" or "seal")await File.WriteAllBytesAsync(file,Enumerable.Range(0,8192).Select(i=>(byte)(i*73+v[i%32])).ToArray());
                switch(kind){
                    case "create":r["gid"]=(await engine.CreateGroupAsync(v,Enum.Parse<GroupPolicy>(Arg("policy"),true),users)).Group.GroupId;break;
                    case "invite":await engine.InviteGroupMembersAsync(id,users);break;
                    case "accept":await engine.AcceptGroupInviteAsync(id);break;
                    case "text":await engine.SendGroupTextAsync(id,v);break;
                    case "file":await engine.SendGroupFileAsync(id,file);break;
                    case "seal": case "sealtext":
                        var path=kind=="seal"?await engine.SealGroupFileAsync(id,file):await engine.SealGroupTextAsync(id,v);
                        r["wire"]=Convert.ToBase64String(await File.ReadAllBytesAsync(path));break;
                    case "remove":await engine.RemoveGroupMemberAsync(id,v);break;
                    case "trust":case "untrust":await engine.SetGroupMemberLocalTrustAsync(id,v,kind=="trust");break;
                    case "endorse":await engine.EndorseGroupMemberAsync(id,v);break;
                    case "rename":await engine.RenameGroupAsync(id,v);break;
                    case "avatar":await engine.UpdateGroupAvatarAsync(id,v);break;
                    case "leave":await engine.LeaveOrDeclineGroupAsync(id);break;
                    default:throw new InvalidDataException("group operation");
                }
            }catch(Exception ex)when(q.TryGetProperty("reject",out var reject)&&reject.GetBoolean()){
                r["denied"]=ex.GetType().Name;
            }finally{if(File.Exists(file))File.Delete(file);}
        }
        else if(op is "file" or "seal" or "sealtext"){
            var seed=Arg("seed");
            var bytes=Enumerable.Range(0,q.GetProperty("size").GetInt32()).Select(i=>(byte)((i*73+seed[i%32])&255)).ToArray();
            r["source"]=Hash5(bytes);
            var input=Temp(" 历史.bin");
            await File.WriteAllBytesAsync(input,bytes);
            if(op=="file"){
                var sent=await engine.SendFileAsync(Arg("key"),input);
                File.Delete(input);
                Check(sent.AttachmentPath!=null && File.ReadAllBytes(sent.AttachmentPath).SequenceEqual(bytes),"sent copy");
            }
            else {
                var path=op=="seal"?await engine.SealFileAsync(Arg("key"),input):await engine.SealTextAsync(Arg("key"),seed);
                r["wire"]=Convert.ToBase64String(await File.ReadAllBytesAsync(path));
            }
        }
        else if(op=="archive" && q.TryGetProperty("automatic",out var automatic) && automatic.GetBoolean()){
            await engine.UpdateSettingsAsync(engine.State.Settings with {AutoBackupIntervalHours=0});
            Check(await engine.RunDueAccountBackupAsync()==null,"disabled");
            for(int index=0;index<2;index++){
                await engine.UpdateSettingsAsync(engine.State.Settings with {
                    AutoBackupIntervalHours=1,AutoBackupRetentionCount=1,
                    AutoBackupLastAtUnixMs=DateTimeOffset.UtcNow.AddHours(-2).ToUnixTimeMilliseconds()
                });
                var current=await engine.RunDueAccountBackupAsync()??throw new InvalidDataException("due");
                var bytes=await File.ReadAllBytesAsync(current);
                if(index==0)r["first"]=Hash5(bytes);
                else r["wire"]=Convert.ToBase64String(bytes);
                Check(await engine.RunDueAccountBackupAsync()==null,"duplicate");
                Check(Directory.GetFiles(paths.Backups,"account-auto-*.json").Single()==current,"retention");
            }
            r["retained"]=1;
            r["auto"]=true;
        }
        else if(op=="archive"){
            r["wire"]=Convert.ToBase64String(await File.ReadAllBytesAsync(await engine.ExportLocalBackupAsync()));
        }
        else if(op is "open" or "restore"){
            var input=Temp(".envelope");
            await File.WriteAllBytesAsync(input,Convert.FromBase64String(Arg("wire")));
            var before=JsonSerializer.Serialize(HistoryRows(engine.State));
            var fileCount=Directory.GetFiles(paths.Received).Length;
            try {
                if(op=="open") await engine.OpenOfflineEnvelopeFileAsync(input);
                else await engine.RestoreLocalBackupAsync(q.TryGetProperty("wrong",out var wrong)&&wrong.GetBoolean()
                    ?native.GenerateRecoveryPhrase().Value:await Words(),input);
                r["outcome"]="ok";
            }
            catch(Exception error){
                r["outcome"]="rejected";
                r["reason"]=error.GetType().Name;
                Check(before==JsonSerializer.Serialize(HistoryRows(engine.State)) &&
                      fileCount==Directory.GetFiles(paths.Received).Length,"mutation on refusal");
            }
            finally { File.Delete(input); }
        }
        else if(op!="rows")throw new InvalidDataException("unknown history command");
        if(q.TryGetProperty("snapshot",out var snapshot)&&snapshot.GetBoolean()){
            var s=engine.State;
            r["groups"]=s.Groups.ToDictionary(g=>g.GroupId,g=>new {
                policy=g.Policy.ToString().ToLowerInvariant(),name=g.Name,owner=g.OwnerKeyId,active=g.IsActive,epoch=g.Epoch,avatar=g.AvatarSeed,
                log=s.GroupEvents.Where(e=>e.GroupId==g.GroupId).OrderBy(e=>e.GroupEpoch).Select(e=>JsonSerializer.Deserialize<JsonElement>(e.PayloadJson)),
                members=s.GroupMembers.Where(m=>m.GroupId==g.GroupId).ToDictionary(m=>m.KeyId,m=>m.Status.ToString().ToLowerInvariant()),
                trusted=s.GroupMembers.Where(m=>m.GroupId==g.GroupId&&m.TrustState==GroupTrustState.Verified).Select(m=>m.KeyId)
            });
        }
        r["rows"]=HistoryRows(engine.State);
        r["proofs"]=engine.State.MultiDeviceAccount!.AppliedEvents.Count;
    }
}
