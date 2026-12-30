"""Check retained private relay files only. Do not print markers, file paths or bytes."""
import base64
import hashlib
import json
from pathlib import Path
import sys

from p0_ledger import ROOT, sha, check

BASE=ROOT/'artifacts/acceptance/Continue-20261230-0838/v12'


def markers(folder,expected):
    source=folder/'trace.jsonl'
    receipt=json.loads((folder/'verified.json').read_text('utf8'))
    check(receipt['real'] and receipt['trace']==sha(source),'unverified')
    samples=set()
    for line in source.read_text('utf8').splitlines():
        e=json.loads(line)
        q=e['data']
        if e['role']!='command':continue
        if e['case']=='burst' and q['op']=='text':
            marker=q['texts'][0][:36]
            check(len(bytes.fromhex(marker[4:]))==16 and all(t.startswith(marker) for t in q['texts']),'text fixture')
            samples.add((marker.encode(),marker.encode('utf-16le')))
        elif q['op']=='file':
            seed=q['seed']
            check(len(bytes.fromhex(seed))==16 and q['size']>=64,'file fixture')
            sample=bytes((i*73+ord(seed[i%32]))&255 for i in range(48))
            samples.add((sample,))
    check(len(samples)==expected,'fixture count')
    probes=set()
    for group in samples:
        probes.update(group)
        probes.add(base64.b64encode(group[0]))
        probes.add(base64.urlsafe_b64encode(group[0]))
    return probes


def scan():
    reports={}
    for tag,n in [('r30_long_2',4),('r30_files_2',16),('r30_load_2',1)]:
        folder=BASE/tag
        probes=markers(folder,n)
        files=sorted(p for p in (folder/'private').rglob('*') if p.is_file())+[folder/'relay.log']
        check(sum(p.suffix=='.sqlite3' for p in files)==2 and sum(p.suffix=='.wal' for p in files)==3,'scope')
        total=hits=0
        hashes=[]
        for path in files:
            check(path.resolve().is_relative_to(folder.resolve()),'scope')
            h=hashlib.sha256()
            tail=b''
            with path.open('rb') as f:
                while chunk:=f.read(4*1024**2):
                    h.update(chunk)
                    total+=len(chunk)
                    block=tail+chunk
                    hits+=int(any(probe in block for probe in probes))
                    tail=block[-128:]
            hashes.append(h.hexdigest())
        reports[tag]=dict(inputs=n,files=len(files),bytes=total,hits=hits,
                          evidence=sha(folder/'verified.json'),
                          inventory=hashlib.sha256(''.join(sorted(hashes)).encode()).hexdigest())
        check(not hits,'marker match')
    return dict(scenario='private relay content scan',runs=reports,script=sha(Path(__file__)))


if __name__=='__main__':
    proof=scan()
    if '--write' in sys.argv:
        with (BASE/'markers.json').open('x',encoding='utf8') as f:
            json.dump(proof,f,indent=2)
    else:check(proof==json.loads((BASE/'markers.json').read_text('utf8')),'scan changed')
    print(sum(x['files'] for x in proof['runs'].values()),sum(x['bytes'] for x in proof['runs'].values()),'zero hits')
