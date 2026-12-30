using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;
using System.Text.Json;
using System.Security.Cryptography;
using System.Text;
void Log(object data)=>Console.WriteLine(JsonSerializer.Serialize(data));
long Now()=>DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
var native=new EnvelopeNativeClient();
var trust=HaDeploymentTrust.LoadBundled()!;
var protocol=new EnvelopeHaProtocol(native);
if(trust.BootstrapUrls.Count!=3)throw new InvalidDataException("bootstrap");
using var http=new HttpClient(new Observation(new SocketsHttpHandler{AllowAutoRedirect=false,UseProxy=false})){Timeout=TimeSpan.FromSeconds(12)};
var states=new List<HaClusterStatus>();
foreach(var url in trust.BootstrapUrls){
    try{
        var cfg=await http.GetStringAsync(url+"/v2/cluster/config");
        var verified=protocol.VerifyConfig(cfg,trust.AdminPublic,Now());
        if(verified.ClusterId!=trust.ClusterId||verified.BusinessNodes.Count!=3)throw new InvalidDataException("cluster");
        var nonce=Guid.NewGuid().ToString("N");
        var body=await http.GetStringAsync(url+"/v2/cluster/status?nonce="+nonce);
        var fields=JsonDocument.Parse(body).RootElement;
        Log(new{url,precheck=true,issued=fields.GetProperty("issued_at").GetString(),at=Now()});
        HaClusterStatus Check()=>protocol.VerifyStatus(cfg,body,nonce,Now(),new HaClusterWatermark(trust.ClusterId!,verified.ControlGeneration,verified.ConfigEpoch,"0"));
        HaClusterStatus status;
        try { status=Check(); }
        catch(EnvelopeNativeException){
            var delta=long.Parse(fields.GetProperty("issued_at").GetString()!)-Now();
            if(delta<=0||delta>3000)throw;
            await Task.Delay((int)Math.Max(25,delta-950));status=Check();
        }
        if(!verified.BusinessNodes.Any(n=>n.NodeId==status.NodeId&&n.PublicUrl.TrimEnd('/')==url.TrimEnd('/')))throw new InvalidDataException("node");
        states.Add(status);
        Log(new{url,status.NodeId,status.Ready,status.LeaderNodeId,status.LeaderTerm,status.ConfigEpoch,status.Mode,status.CommitIndex,status.AppliedIndex,status.Capabilities,verified=true,at=Now()});
    }catch(Exception e){Log(new{url,error=e.GetType().Name,message=e.Message[..Math.Min(160,e.Message.Length)],verified=false});}
}
if(states.Count!=3||states.Count(s=>s.Ready)!=1||states.Select(s=>s.LeaderTerm).Distinct().Count()!=1)return 2;
using var client=new EnvelopeHaServerClient(native,trust,null,null,(json,w,c)=>Task.CompletedTask,http);
var st=await client.DiscoverAsync();
Log(new{state=client.State.ToString(),st.NodeId,st.LeaderTerm,at=Now()});
if(client.State!=HaConnectionState.ReadyNormal)return 3;
// Only query the public directory for the newly generated, never registered test identity.
var root=native.RecoverIdentity("Compatibility",native.GenerateRecoveryPhrase());
try{
    await client.SendAsync("v2/accounts/devices/lookup","lookup_device_roster",new{owner_key_id=root.KeyId},root.IdentityJson,root.KeyId,Guid.NewGuid().ToString("N"),CancellationToken.None);
    Log(new{unexpectedRoster=true});return 4;
}catch(EnvelopeHaServerException e){
    bool advertised=st.Capabilities.Contains("account-devices");
    bool expected=advertised ? e.Code=="AUTH_FAILED" && e.Reason is "NOT_REGISTERED" or "DEVICE_ROSTER_NOT_FOUND" :
        e.Code=="ACCOUNT_DEVICES_UNAVAILABLE";
    Log(new{lookup=true,http=(int)e.StatusCode,e.Code,e.Reason,expected,at=Now()});
    return expected?0:5;
}catch(Exception e){Log(new{lookup=true,error=e.GetType().Name,at=Now()});return 6;}

sealed class Observation(HttpMessageHandler next):DelegatingHandler(next)
{
    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request,CancellationToken token)
    {
        var path=request.RequestUri.AbsolutePath;
        if (path is not ("/v2/cluster/status" or "/v2/cluster/config" or "/v2/accounts/devices/lookup"))
            throw new InvalidOperationException("read-only operation only");
        var res=await base.SendAsync(request,token);
        if(path.EndsWith("/lookup"))Console.WriteLine(JsonSerializer.Serialize(new{path,status=(int)res.StatusCode}));

        return res;
    }
}
