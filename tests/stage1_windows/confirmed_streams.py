"""D5 large offline USB carrier with per-block acknowledgments."""
import base64
import hashlib
import os
import re
import sys
import uuid
from pathlib import Path

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'stream'))
import streams as s
from streams import g,live,require

original=s.carry


def confirmed(batch,phone,n,sealed,upload):
    if not upload or not batch.vm:return original(batch,phone,n,sealed,upload)
    require(g.APP==live.APP=='com.iamlouis.envelope.fil05' and phone in live.PHONES and n==1024,'isolated transfer')
    name=batch.names[phone]
    require(re.fullmatch('[0-9a-f]{32}',name),'store')
    local=batch.local/batch.names['U-W']/f'outgoing-{n}.envelope'
    require(local.resolve(strict=True)==local and local.stat().st_size==sealed['wireBytes'],'source')
    directory='files/'+name+'.data'
    leaf=f'incoming-{n}.envelope'
    part='part-'+uuid.uuid4().hex
    profile=batch.profile
    live.guard_phone(profile,phone,720)
    require(not live.adb(profile,phone,'shell','pidof '+g.APP+' || true').strip(),'worker still open')
    def shell(cmd,data=None,timeout=60):
        prefix=f'test ! -L {directory} && cd {directory} && test ! -L {part} && test ! -L {leaf} && '
        return live.private(profile,phone,prefix+cmd,data=data,timeout=timeout).decode('ascii').split()
    shell(f'test ! -e {leaf} && test ! -e {part} && set -C && : > {leaf} && : > {part}')
    sha=hashlib.sha256()
    written=0
    count=0
    with local.open('rb') as src:
        while data:=src.read(16*s.MIB):
            if count%8==0:live.guard_phone(profile,phone,180)
            digest=hashlib.sha256(data).hexdigest()
            for attempt in range(3):
                # Do not append until the remote shell has closed the scratch
                # descriptor, replied with its hash and confirmed the offset.
                cmd=f'base64 -d > {part}'
                answer=shell(cmd+f' && sha256sum {part}',base64.b64encode(data))
                if answer==[digest,part]:break
            else:raise RuntimeError('block verification')
            require(shell(f'test $(wc -c < {leaf}) -eq {written} && cat {part} >> {leaf} && wc -c < {leaf}')
                    ==[str(written+len(data))],'block offset')
            sha.update(data)
            written+=len(data)
            count+=1
            batch.log('carrier',dict(block=count,actor=phone,end=written,attempts=attempt+1,sha=digest))
            if count%16==0:print('confirmed',count,written,flush=True)
    require(written==sealed['wireBytes'] and sha.hexdigest()==sealed['wireSha'],'carrier host digest')
    live.guard_phone(profile,phone,180)
    require(shell(f'sha256sum {leaf}',timeout=150)==[sealed['wireSha'],leaf],'carrier device digest')
    live.guard_phone(profile,phone,90)


if __name__=='__main__':
    os.environ['ENVELOPE_D4_BACKLOG']='120'
    os.environ['ENVELOPE_D4_AUDIT']='1'
    s.carry=confirmed
    g.main(s.Batch,[Path(__file__).resolve(),*s.HERE.glob('*.py'),*s.HERE.glob('*.inc'),
        *s.F.glob('*.py'),*s.F.glob('*.cs'),*s.F.glob('*.dart'),g.NET/'four.py',g.NET/'Program.cs',
        g.NET/'android/prepare.py',g.HERE/'check/verify.py',Path(live.__file__),Path(g.lab.__file__)])

