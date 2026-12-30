"""Instrument only fresh D5 copies. Keep release sources unchanged."""
import re
import shutil
import subprocess
import sys
from pathlib import Path

here=Path(__file__).resolve().parent
net=here.parent/'net01'
work=Path(sys.argv[1]).resolve(strict=True)
subprocess.run([sys.executable,'-B',str(net/'android/prepare.py'),str(work),'--files'],check=True)
phone=work/'phone/lib'
runner=work/'guard-runner'
runner.mkdir()

def patch(path,needle,replacement):
    source=path.read_text('utf8')
    if source.count(needle)!=1:raise ValueError(needle)
    path.write_text(source.replace(needle,replacement),'utf8')


patch(phone/'groups.dart','      await db.upsertContact(r);','      // Only the verified payload can add contacts.')
patch(phone/'net01.dart',"    final base=Uri.parse(cfg['url'] as String);","""    if(step=='introFail' && path.startsWith('v2/intro-sessions/') && path.endsWith('/response')) {
      emit({'droppedIntro':true});
      throw const RelayHaException('TRANSPORT_ERROR');
    }
    final base=Uri.parse(cfg['url'] as String);""")
marker="    if (op=='send5'||op=='seal5') {"
patch(phone/'files.dart',marker,(here/'phone.inc').read_text('utf8')+'\n'+marker)
for f in net.glob('*.cs'):shutil.copyfile(f,runner/f.name)
shutil.copyfile(here.parent/'files/Files.cs',runner/'Files.cs')
marker='        var before=JsonSerializer.Serialize(Rows5(engine.State,root));'
patch(runner/'Files.cs',marker,(here/'desktop.inc').read_text('utf8')+'\n'+marker)
patch(runner/'Files.cs','using System.Text.Json;','using System.Text.Json;\nusing Envelope.Windows.Core.Networking;')
patch(runner/'Program.cs','    sealed class LabHttp : DelegatingHandler','    static bool BlockIntro;\n    sealed class LabHttp : DelegatingHandler')
patch(runner/'Program.cs','            var mapped=new Uri(destination,uri.PathAndQuery);',"""            if(BlockIntro && path.StartsWith("/v2/intro-sessions/") && path.EndsWith("/response")){
                Emit(new {droppedIntro=true});
                throw new HttpRequestException("lab reply unavailable");
            }
            var mapped=new Uri(destination,uri.PathAndQuery);""")
source=(here.parent/'groups/Groups.cs').read_text('utf8')
start=source.index('        foreach (var row in cfg.GetProperty("contacts")')
end=source.index('        await store.SaveAsync(state);',start)
(runner/'Groups.cs').write_text(source[:start]+'        Check(!state.Settings.AutoSyncEnabled,"lab");\n'+source[end:],'utf8')
xml=(net/'Net01.csproj').read_text('utf8').replace('    <Compile Include="../files/Files.cs" />','')
xml=xml.replace('    <Compile Include="../groups/Groups.cs" />','')
xml=re.sub('Include="([.][.]/[^"]+)"',lambda m:'Include="'+str((net/m[1]).resolve(strict=True))+'"',xml)
(runner/'Net01.csproj').write_text(xml,'utf8')
