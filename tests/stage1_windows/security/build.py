"""Compile the failure point only into a separate temporary acceptance build."""
from pathlib import Path
import os,sys
here=Path(__file__).resolve().parent
root=here.parents[2]
work=Path(sys.argv[1]).resolve(strict=True)
if work.parent!=Path(os.environ['LOCALAPPDATA'])/'Temp' or not work.name.startswith('Envelope-D7-'):
    raise ValueError('isolated work folder')
vault=root/'apps/envelope_windows/Envelope.Windows.Core/Security/WindowsSecureStore.cs'
sync=here.parent/'sync/Sync.cs'
def patch(p,pairs):
    text=p.read_text('utf8')
    for old,new in pairs:
        if text.count(old)!=1:raise ValueError(old)
        text=text.replace(old,new)
    (work/p.name).write_text(text,'utf8')
patch(vault,[('    private const string MasterKeyFileName',
             '    public static Action<string>? TestBeforeReplace;\n    private const string MasterKeyFileName'),
             ('            if (timing is not null) timing.CloseUs = timing.Mark();',
              '            TestBeforeReplace?.Invoke(targetPath);\n            if (timing is not null) timing.CloseUs = timing.Mark();')])
patch(sync,[('                case "state":break;', '''                case "state":break;
                case "security": case "diagnostics": case "capacity": case "abortWrite": case "denyApproval":
                    await Security(action,cfg,q,reply,store,engine,i);
                    break;''')])
(work/'probe.targets').write_text(f'''<Project>
  <ItemGroup Condition="'$(MSBuildProjectName)' == 'Envelope.Windows.Core'">
    <Compile Remove="Security/WindowsSecureStore.cs" />
    <Compile Include="{work}/WindowsSecureStore.cs" />
  </ItemGroup>
  <ItemGroup Condition="'$(MSBuildProjectName)' == 'Net01'">
    <Compile Remove="../sync/Sync.cs" />
    <Compile Include="{work}/Sync.cs" />
    <Compile Include="{here}/Security.cs" />
  </ItemGroup>
</Project>''','utf8')

