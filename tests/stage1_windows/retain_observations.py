"""Copy receipt observations only after a matched, successful lab audit."""
from pathlib import Path
from hashlib import sha256
import json
import os
import re
import sys


def archive(work,folder):
    if (work.parent != (Path(os.environ['LOCALAPPDATA'])/'Temp').resolve() or
        not work.name.startswith('Envelope-D5-') or not folder.is_relative_to(
            Path(__file__).resolve().parents[2]/'artifacts/acceptance')):
        raise ValueError('isolated directories required')
    def read(p):return json.loads(p.read_text('utf8'))
    def check(ok,label):
        if not ok:raise ValueError(label)
    audit=read(folder/'audit.json')
    check(audit['verified'] and audit==read(folder/'host-inventory.json') and
          len(audit['ids'])==audit['result_guards_verified']==8 and read(folder/'retired.json')['vm'],'completion')
    matches=[]
    for p in work.glob('read-interop-*/guard-times.json'):
        check(p.resolve()==p and p.parent.resolve().parent==work,'unexpected link')
        if read(p.parent/'relay.json')==read(folder/'relay.json') and read(p.parent/'relay-done.json')==audit:
            matches.append(p)
    origin,=matches
    times=read(origin)
    check(len(times)==8 and all(re.fullmatch(r'[a-zA-Z0-9_-]{43}',k) and isinstance(v,int)
                                for k,v in times.items()),'signed result observations')
    dest=folder/'guard-times.json'
    if not dest.exists():
        with dest.open('xb') as f:f.write(origin.read_bytes())
    check(dest.read_bytes()==origin.read_bytes(),'retained clock')
    print(len(times),sha256(dest.read_bytes()).hexdigest())


if __name__=='__main__':archive(*[Path(p).resolve(strict=True) for p in sys.argv[1:]])

