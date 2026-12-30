using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Security;

internal static partial class Program
{
    static async Task Security(string op,JsonElement cfg,JsonElement req,Dictionary<string,object?> result,
        SecureClientStateStore store,EnvelopeClientEngine engine,int seq)
    {
        if(op=="denyApproval")
        {
            Check(engine.State.MultiDeviceAccount?.RootIdentityJson is null,"secondary");
            try {
                await engine.ApproveDeviceLinkAsync(req.GetProperty("request").GetRawText(),req.GetProperty("challenge").GetString()!);
                throw new InvalidDataException("role boundary");
            }
            catch(InvalidOperationException e) when(e.Message.Contains("恢复凭据",StringComparison.Ordinal))
            { result["not_primary"]=true; }
            return;
        }
        var id=cfg.GetProperty("name").GetString()!;
        Check(Guid.TryParseExact(id,"N",out _),"lab storage");
        var home=Path.Combine(AppContext.BaseDirectory,id);
        var folder=Path.Combine(home,"vault");
        var file=Path.Combine(folder,"state-windows-client-state.vault.json");
        var state=await store.LoadAsync();
        Check(state.Messages.Count>0 && state.Identity!=null,"baseline");
        var digest=SHA256.HashData(File.ReadAllBytes(file));
        if(op=="diagnostics")
        {
            var texts=state.Messages.Where(m=>!m.IsHidden).Select(m=>m.Text).ToArray();
            Check(texts.Length==12,"diagnostic baseline");
            var log=new Envelope.Windows.Core.Diagnostics.DiagnosticLogService(Path.Combine(home,"diagnostic-input"));
            await log.WriteAsync("warn","storage_failure",new Dictionary<string,object?> {
                ["error"]="FormatException: "+texts.First(),["attempt"]=3,
                ["nested"]=new[]{new { detail=texts.Last(), stackTrace=texts.First() }}
            });
            string export=log.ExportTo(Path.Combine(home,"diagnostic-output"));
            var lines=File.ReadAllText(Directory.GetFiles(export,"*.jsonl").Single());
            using var parsed=JsonDocument.Parse(lines);
            Check(!texts.Any(t=>lines.Contains(t,StringComparison.Ordinal)) &&
                parsed.RootElement.GetProperty("error").GetString()=="<redacted>" &&
                parsed.RootElement.GetProperty("attempt").GetInt32()==3,"diagnostic export");
            Check(!Directory.EnumerateFiles(folder,"*.tmp").Any(),"abandoned write");
            result["safe_export"]=true;
            result["temporary"]=0;
            return;
        }
        if(op is "capacity" or "abortWrite")
        {
            bool full=false, reached=false;
            state.Settings=state.Settings with {AutoSyncEnabled=!state.Settings.AutoSyncEnabled};
            WindowsSecureStore.TestBeforeReplace=target=>{
                Check(target==file,"target");
                reached=true;
                if(op=="abortWrite")
                {
                    Emit(new {barrier="before_replace",seq,rows=state.Messages.Count(m=>!m.IsHidden),physical=state.Messages.Count});
                    Environment.Exit(71);
                }
                throw new IOException("Injected disk full",unchecked((int)0x80070070));
            };
            try { await store.SaveAsync(state); }
            catch(SecureStoreException e) when(e.InnerException is IOException io &&
                    io.HResult==unchecked((int)0x80070070)) {full=true;}
            finally {WindowsSecureStore.TestBeforeReplace=null;}
            Check(reached && full && op=="capacity" && digest.SequenceEqual(SHA256.HashData(File.ReadAllBytes(file)))
                && (await store.LoadAsync()).Settings.AutoSyncEnabled!=state.Settings.AutoSyncEnabled,"prior commit");
            result["proof"]=new {full,restored=true,source="injected_hresult_80070070"};
            return;
        }
        Check(op=="security" && File.Exists(Path.Combine(folder,"master-key.dpapi")),"protected key");
        using var vault=new WindowsSecureStore(folder);
        var sample="d7-"+Guid.NewGuid().ToString("N");
        var path=Path.Combine(folder,"state-"+sample+".vault.json");
        await vault.SaveStateAsync(sample,new[]{state.Messages[0].Text});
        var original=File.ReadAllBytes(path);
        Check((await vault.LoadStateAsync<string[]>(sample))!.Single()==state.Messages[0].Text,"positive control");
        async Task Reject(byte[] changed)
        {
            await File.WriteAllBytesAsync(path,changed);
            bool denied=false;
            try {await vault.LoadStateAsync<string[]>(sample);}
            catch(SecureStoreException e) when(e.InnerException is CryptographicException) {denied=true;}
            Check(denied && changed.SequenceEqual(File.ReadAllBytes(path)),"reject and preserve");
        }
        try {
            await Reject(File.ReadAllBytes(file));
            var envelope=JsonNode.Parse(original)!;
            var cipher=Convert.FromBase64String(envelope["ciphertext"]!.GetValue<string>());
            cipher[0]^=1;
            envelope["ciphertext"]=Convert.ToBase64String(cipher);
            await Reject(JsonSerializer.SerializeToUtf8Bytes(envelope));
        } finally {await File.WriteAllBytesAsync(path,original);}
        Check((await vault.LoadStateAsync<string[]>(sample))!.Single()==state.Messages[0].Text &&
              digest.SequenceEqual(SHA256.HashData(File.ReadAllBytes(file))),"post control");
        var files=Directory.EnumerateFiles(home,"*",SearchOption.AllDirectories).ToArray();
        foreach(var name in files)
        {
            var data=File.ReadAllBytes(name);
            foreach(var text in state.Messages.Select(m=>m.Text).Append(state.Identity!.IdentityJson))
                Check(data.AsSpan().IndexOf(Encoding.UTF8.GetBytes(text))<0 &&
                      data.AsSpan().IndexOf(Encoding.Unicode.GetBytes(text))<0,"sensitive marker");
        }
        result["proof"]=new {slot_rejected=true,change_rejected=true,preserved=true,dpapi=true,
            scanned=files.Length,marker_hits=0,temporary=files.Count(f=>f.EndsWith(".tmp"))};
    }
}
