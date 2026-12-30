using System.Text.Json;
using System.Text.Json.Nodes;
using System.Security.Cryptography;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Security;
using Envelope.Windows.Services;

internal static partial class Program
{
    static string Hash5(byte[] data) => Convert.ToHexString(SHA256.HashData(data)).ToLowerInvariant();

    static object[] Rows5(WindowsClientState state,string root)
    {
        return state.Messages.OrderBy(m=>m.EnvelopeId).Select(m=>
        {
            var row=new Dictionary<string,object> {
                ["id"]=m.EnvelopeId, ["peer"]=m.PeerKeyId,
                ["direction"]=m.Direction.ToString().ToLowerInvariant()
            };
            if (!string.IsNullOrEmpty(m.AttachmentPath))
            {
                Check(Path.GetFullPath(m.AttachmentPath).StartsWith(Path.GetFullPath(root)+Path.DirectorySeparatorChar,
                    StringComparison.OrdinalIgnoreCase),"non-lab attachment");
                var export=Path.Combine(root,Guid.NewGuid().ToString("N")+".bin");
                File.Copy(m.AttachmentPath,export);
                try {
                    var bytes=File.ReadAllBytes(export);
                    row["bytes"]=bytes.Length;
                    row["hash"]=Hash5(bytes);
                } finally { File.Delete(export); }
            }
            return (object)row;
        }).ToArray();
    }

    static object Directory5(WindowsClientState s) => new {
        contacts=s.Contacts.Select(c=>c.KeyId).Order().ToArray(),
        groups=s.Groups.Select(g=>g.GroupId).Order().ToArray(),
        events=s.GroupEvents.Where(e=>e.Type!="group_message").Select(e=>e.EventId).Order().ToArray()
    };

    static async Task RunFiles(string op,JsonElement q,Dictionary<string,object?> r,
        EnvelopeClientEngine engine,EnvelopeNativeClient native,string root,string[] targets)
    {
        string Arg(string key)=>q.GetProperty(key).GetString()!;
        var before=JsonSerializer.Serialize(Rows5(engine.State,root));
        r["key"]=engine.State.Identity!.KeyId;
        if(op is "send5" or "seal5")
        {
            var seed=Arg("seed");
            Check(seed.Length==32,"seed");
            var bytes=Enumerable.Range(0,8192).Select(i=>(byte)((i*73+seed[i%32])&255)).ToArray();
            var path=Path.Combine(root,Guid.NewGuid().ToString("N")+".bin");
            await File.WriteAllBytesAsync(path,bytes);
            r["source"]=Hash5(bytes);
            if(op=="send5") r["id"]=(await engine.SendFileAsync(targets.Single(),path)).EnvelopeId;
            else {
                var file=await engine.SealFileAsync(targets.Single(),path);
                r["wire"]=Convert.ToBase64String(await File.ReadAllBytesAsync(file));
                r["id"]=engine.State.SealedEnvelopes.Last(x=>x.Path==file).EnvelopeId;
            }
        }
        else if(op=="open5")
        {
            var path=Path.Combine(root,Guid.NewGuid().ToString("N")+".envelope");
            await File.WriteAllBytesAsync(path,Convert.FromBase64String(Arg("wire")));
            try {
                var result=await engine.OpenOfflineEnvelopeFileAsync(path);
                r["id"]=result.Message.EnvelopeId;
                r["outcome"]=result.Duplicate?"duplicate":"accepted";
            }
            catch(Exception ex) when(ex is not IOException || ex is InvalidDataException)
            {
                r["outcome"]="rejected";
                r["exception"]=ex.GetType().Name;
            }
            finally {File.Delete(path);}
            if((string)r["outcome"]! != "accepted")
                Check(before==JsonSerializer.Serialize(Rows5(engine.State,root)),"refusal changed history");
        }
        else if(op=="backup5")
        {
            using var source=new WindowsSecureStore(Path.Combine(root,"vault"));
            var phrase=await source.ReadRecoveryPhraseAsync() ?? throw new InvalidDataException("missing lab recovery");
            var path=await engine.ExportLocalBackupAsync();
            var raw=await File.ReadAllBytesAsync(path);
            r["encrypted"]=Hash5(raw);
            var wrapper=JsonNode.Parse(raw)!.AsObject();
            r["contents"]=wrapper["contents"];
            var sealedText=(string)wrapper["envelope_b64"]!;
            wrapper["envelope_b64"]=sealedText[..100]+(sealedText[100]=='A'?"B":"A")+sealedText[101..];
            var bad=path+".damaged";
            await File.WriteAllTextAsync(bad,wrapper.ToJsonString());
            var isolated=Path.Combine(root,"restored");
            Check(!Directory.Exists(isolated),"used restore destination");
            var paths=new EnvelopePaths(Path.Combine(isolated,"profile"),Path.Combine(isolated,"local"));
            paths.EnsureCreated();
            using var vault=new WindowsSecureStore(Path.Combine(isolated,"vault"));
            var store=new SecureClientStateStore(vault);
            var diagnostics=new DiagnosticLogService(paths.Logs);
            r["before"]=Directory5(engine.State);
            await using(var other=new EnvelopeClientEngine(native,store,paths,diagnostics,null,null,null))
            {
                await other.InitializeAsync();
                var errors=new Dictionary<string,string>();
                foreach(var kind in new[]{"wrong","corrupt"})
                {
                    try {
                        await other.RestoreLocalBackupAsync(kind=="wrong"?native.GenerateRecoveryPhrase().Value:phrase.Value,
                            kind=="wrong"?path:bad);
                    }
                    catch(Exception error) {errors[kind]=error.GetType().Name;}
                    Check(other.State.Identity==null && other.State.Contacts.Count==0 && other.State.Messages.Count==0,
                        "invalid backup changed destination");
                }
                Check(errors.Count==2,"invalid backup");
                r["denials"]=errors;
                await other.RestoreLocalBackupAsync(phrase.Value,path);
            }
            var restored=await store.LoadAsync();
            r["after"]=Directory5(restored);
            r["recovered"]=restored.Identity!.KeyId;
            r["restoredRows"]=Rows5(restored,isolated);
            Check(before==JsonSerializer.Serialize(Rows5(engine.State,root)),"backup changed source");
        }
        else if(op!="rows5") throw new InvalidDataException("file probe");
        r["rows"]=Rows5(engine.State,root);
    }
}
