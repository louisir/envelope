"""Production-only communications runner, disposable accounts and retail trust only."""
from pathlib import Path
import sys,json,zipfile
here=Path(__file__).resolve().parent
m=here.parent
work=Path(sys.argv[1])
exec(compile((m/'formal/md/prepare.py').read_text('utf8').replace('mdf31','pr3101'),'prepare-stage','exec'))
trust=json.loads(zipfile.ZipFile(archive).read('envelope-ha.json'))
assert trust['cluster_id']=='envelope-managed-20260920'
net=w/'phone/lib/net01.dart'
s=net.read_text('utf8')
s=s[:s.index("    need((cfg['cluster']")] + """    need(op=='sync' && cfg['cluster']=='envelope-managed-20260920','production flow');
    final trust=jsonDecode((await channel.invokeMethod<String>('release'))!);
    need(trust['cluster_id']==cfg['cluster'] && trust['admin_public']==cfg['admin'],'pinned cluster');
    final relay=AndroidRelayHaClient(adminPublic:trust['admin_public'],clusterId:trust['cluster_id'],
      bootstrapUrls:(trust['bootstrap_urls'] as List).cast<String>().map((s)=>s+'/').toList(),
      native:page._nativeCore.haV2,store:db.relayHa);
    final signed=await relay.discover();
    need(signed['ready']==true && (signed['capabilities'] as List).contains('account-devices'),'leader');
    emit({'live':signed['node_id'],'term':signed['leader_term'],'epoch':signed['config_epoch']});
""" + s[s.index("    page._androidRelayClient=Future.value(relay);"):]
net.write_text(s,'utf8')
cs=w/'guard-runner/Sync.cs'
s=(m/'sync/Sync.cs').read_text('utf8')
a=s.index('        Check(cluster.StartsWith')
b=s.index('        using var http=',a)
s=s[:a]+'''        Check(cluster=="envelope-managed-20260920","production");
        var trust=new HaDeploymentTrust("ADMIN",["https://envelope.iamlouis.online/","https://envelope2.iamlouis.online/","https://envelope3.iamlouis.online/"],cluster);
        var handler=new ProductionHttp();
'''.replace('ADMIN',trust['admin_public'])+s[b:]
cs.write_text(s+"""
internal sealed class ProductionHttp:DelegatingHandler
{
    public Action? BeforePage {get;set;}
    public ProductionHttp():base(new HttpClientHandler{AllowAutoRedirect=false,UseProxy=false}){}
    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage message,CancellationToken token){
        var uri=message.RequestUri!;
        if(uri.Scheme!="https" || !uri.IsDefaultPort || !uri.AbsolutePath.StartsWith("/v2/") ||
            uri.Host is not ("envelope.iamlouis.online" or "envelope2.iamlouis.online" or "envelope3.iamlouis.online"))
            throw new InvalidOperationException("unexpected relay");
        var result=await base.SendAsync(message,token);
        Console.WriteLine(JsonSerializer.Serialize(new {http=uri.AbsolutePath,status=(int)result.StatusCode,host=uri.Host}));
        return result;
    }
}
""",'utf8')
xml=w/'guard-runner/Net01.csproj'
edit(xml,next(line for line in xml.read_text('utf8').splitlines() if 'sync/Sync.cs' in line),'')
