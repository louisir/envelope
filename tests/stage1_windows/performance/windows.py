"""Build input for the opt-in history fixture, outside the production solution."""
from pathlib import Path
import shutil,sys,os
here=Path(__file__).resolve().parent
root=here.parents[2]
work=Path(sys.argv[1]).resolve(strict=True)
if not work.is_relative_to(Path(os.environ['LOCALAPPDATA'])/'Temp') or not work.name.startswith('Envelope-D6-'):
    raise ValueError('temp location')
src=root/'apps/envelope_windows/Envelope.Windows.Acceptance'
out=work/'bench'
out.mkdir()
for p in src.glob('*.cs'):shutil.copyfile(p,out/p.name)
shutil.copyfile(here/'Performance.cs',out/'Performance.cs')
def patch(source,edits):
    s=source.read_text('utf8')
    for a,b in edits:
        if s.count(a)!=1:raise ValueError(a)
        s=s.replace(a,b)
    (out/source.name).write_text(s,'utf8')
patch(src/'Envelope.Windows.Acceptance.csproj',[('../Envelope.Windows/Envelope.Windows.csproj',
      (src.parent/'Envelope.Windows/Envelope.Windows.csproj').as_posix())])
# No direct endpoint publication from the isolated HA performance client.
patch(src/'Fixture.cs',[('return base.SendAsync(request, token);',"""if (uri.AbsolutePath == "/v2/devices/register")
            throw new HttpRequestException("No direct route in this test");
        return base.SendAsync(request, token);""")])
patch(src/'ChatProbe.cs',[('internal sealed class ChatProbe','internal sealed partial class ChatProbe')])
patch(src/'Program.cs',[
    ('await fixture.InstallAsync(store);','''await fixture.InstallAsync(store);
        bool fill = File.Exists(Path.Combine(_root,"fill10000"));
        bool measure = File.Exists(Path.Combine(_root,"measure10000"));
        if (fill && measure) throw new InvalidDataException("ambiguous phase");
        if (!measure) await BenchHistory.PrepareAsync(store,fixture,fill);
        if (fill) { Output("filled", new { ok=true, count=(await store.LoadAsync()).Messages.Count }); return; }'''),
    ('await probe.InitializeAsync();','''if (measure)
        {
            Output("bench", await probe.BenchAsync());
            return;
        }
        await probe.InitializeAsync();''')])
