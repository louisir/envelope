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

patch(phone/'android_secure_store.dart',"""    final bytes = local(uri).readAsBytesSync();
    return bytes.sublist(offset, (offset + length).clamp(offset, bytes.length));""",
"""    final reader=local(uri).openSync();
    try {
      reader.setPositionSync(offset);
      return reader.readSync(length);
    } finally {reader.closeSync();}""")
marker="    if (op=='send5'||op=='seal5') {"
patch(phone/'files.dart',marker,(here/'phone.inc').read_text('utf8')+'\n'+marker)
for f in net.glob('*.cs'):shutil.copyfile(f,runner/f.name)
shutil.copyfile(here.parent/'files/Files.cs',runner/'Files.cs')
marker='        var before=JsonSerializer.Serialize(Rows5(engine.State,root));'
patch(runner/'Files.cs',marker,(here/'desktop.inc').read_text('utf8')+'\n'+marker)
xml=(net/'Net01.csproj').read_text('utf8').replace('    <Compile Include="../files/Files.cs" />','')
xml=re.sub('Include="([.][.]/[^"]+)"',lambda m:'Include="'+str((net/m[1]).resolve(strict=True))+'"',xml)
(runner/'Net01.csproj').write_text(xml,'utf8')
