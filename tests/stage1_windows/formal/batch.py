"""New test-only app identity. Share the same 21-boundary checks."""
import sys
from pathlib import Path
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parent/'boundaries'))
import boundary as b
g=b.g
g.APP=g.mixed.APP=g.live.APP='com.iamlouis.envelope.edge31'
g.mixed.COMPONENT=g.APP+'/com.iamlouis.envelope.Net01'
if __name__=='__main__':
    g.os.environ['ENVELOPE_D4_AUDIT']='1'
    g.main(b.Boundary,[*here.glob('*.py'),*b.here.glob('*.py'),*b.here.glob('*.inc'),g.NET/'four.py',g.NET/'Program.cs',
        g.NET/'android/prepare.py',here.parent/'files/files.py',here.parent/'stream/prepare.py',
        Path(g.live.__file__),Path(g.lab.__file__)])

