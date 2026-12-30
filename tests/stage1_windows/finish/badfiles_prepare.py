"""Create a private sender for checksum test vectors. No change to any receiver."""
import os
from pathlib import Path
import sys,shutil

root=Path(__file__).resolve().parents[3]
work=Path(sys.argv[1]).resolve(strict=True)
if work.parent!=Path(os.environ['LOCALAPPDATA'])/'Temp' or not work.name.startswith('Envelope-D7-'):
    raise ValueError('lab only')
core=root/'apps/envelope_windows/Envelope.Windows.Core'
dst=work/'checksum-core'
shutil.copytree(core,dst,ignore=shutil.ignore_patterns('bin','obj','.vs','*.user'))
p=dst/'Application/EnvelopeClientEngine.DeviceFiles.cs'
s=p.read_text('utf8')
for a,b in [
    ('var hash = LowerHash(file.Data);',"""var hash = file.Data.Length == 8194 ? new string('0', 64) : LowerHash(file.Data);"""),
    ('part_hash = LowerHash(bytes),',"""part_hash = file.Data.Length == 8193 ? new string('0', 64) : LowerHash(bytes),""")]:
    if s.count(a)!=1:raise ValueError(a)
    s=s.replace(a,b)
p.write_text(s,'utf8')
