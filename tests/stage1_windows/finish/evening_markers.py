"""Check known synthetic text and file content in only the corresponding private relay artifacts."""
from pathlib import Path
from collections import Counter
import base64
import hashlib
import json
import sys
from marker_1230 import ROOT, sha, check

BASE = ROOT/'artifacts/acceptance/Recovery-20261230-1657'


def inspect(folder):
    source = folder/'trace.jsonl'
    report = json.loads((folder/'verified.json').read_text('utf8'))
    check(report['real'] and report['trace']==sha(source),'trace')
    probes = set()
    count = Counter()
    for line in source.read_text('utf8').splitlines():
        entry = json.loads(line)
        req = entry['data']
        if entry['role']!='command' or req['negative']:
            continue
        kind = req.get('kind',req['op'])
        if kind not in ('text','file'):
            continue
        for value in req.get('texts') or [req.get('value') or req['seed']]:
            check(len(value)>=32, 'sample')
            if kind=='text':
                buf = value.encode()
                probes.add(value.encode('utf-16le'))
            else:
                check(len(value)==32,'seed')
                buf = bytes((i*73+ord(value[i%32]))&255 for i in range(48))
            count[kind]+=1
            probes.update((buf,base64.b64encode(buf),base64.urlsafe_b64encode(buf)))
    check(probes, 'no input')
    paths = sorted(p for p in (folder/'private').rglob('*') if p.is_file())+[folder/'relay.log']
    check(sum(p.suffix=='.sqlite3' for p in paths)==2 and sum(p.suffix=='.wal' for p in paths)==3,'scope')
    total, hashes = 0, []
    overlap = max(map(len,probes))-1
    for path in paths:
        check(path.resolve().is_relative_to(folder.resolve()),'scope')
        digest = hashlib.sha256()
        tail = b''
        with path.open('rb') as f:
            while buf:=f.read(1024**2):
                digest.update(buf)
                total+=len(buf)
                block = tail+buf
                if block.count(0)!=len(block):
                    check(not any(p in block for p in probes),'marker present')
                tail = block[-overlap:]
        hashes.append(digest.hexdigest())
    return dict(samples=dict(count),hits=0,bytes=total,files=len(paths),proof=sha(folder/'verified.json'),
                inventory=hashlib.sha256(''.join(sorted(hashes)).encode()).hexdigest())


if __name__=='__main__':
    dest = BASE/'review/known-markers.json'
    scope = [n for path in ('joined','evening') for n in
             json.loads((BASE/'review'/f'{path}.json').read_text('utf8'))['runs']]
    check(len(set(scope))==len(scope)==11, 'scope')
    runs = {name:inspect(BASE/'retry'/name) for name in scope}
    data = dict(script=sha(Path(__file__)),runs=runs)
    if '--write' in sys.argv:
        with dest.open('x',encoding='utf8') as f:
            json.dump(data,f,indent=2)
    check(data==json.loads(dest.read_text('utf8')), 'inventory changed')
    print(sum((Counter(r['samples']) for r in runs.values()),Counter()),
          sum(r['bytes'] for r in runs.values()),sum(r['files'] for r in runs.values()),'zero matches')
