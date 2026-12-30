"""Cross-check retired batch proofs and retail component digests. No network access."""
from pathlib import Path
import json,sys,hashlib
root=Path(sys.argv[1]).resolve(strict=True)
def read(f):return json.loads(f.read_text('utf8'))
def check(value,what):
    if not value:raise ValueError(what)
def lines(f):return [json.loads(x) for x in f.read_text('utf8').splitlines() if x.startswith('{')]
pkg=read(root/'release-check.json')
result={}
for f in ['verified-local.jsonl','vm-310048.log']:
    rows=lines(root/f)
    valid=[e for e in rows if e.get('verified') is True]
    check(len(valid)==3 and {e['NodeId'] for e in valid}=={'s1','s2','s3'},'nodes')
    leaders=[e for e in rows if e.get('state')=='ReadyNormal']
    check(len(leaders)==1 and any(e.get('expected') is True and e.get('lookup') for e in rows),'readiness')
    result[f]={'leader':leaders[0]['NodeId'],'term':leaders[0]['LeaderTerm'],'nodes':valid}
for group in ['round1','round2']:
    folder=root/group
    freeze=read(folder/'freeze.json')
    for name in ('Envelope.Windows.Core.dll','Envelope.Windows.dll','envelope_ffi.dll'):
        check(freeze['files'][name]==pkg['windows'][name],name)
    actual=[p for p in folder.glob('probe*') if (p/'retired.json').is_file() and read(p/'candidate.json')['frozen']==freeze]
    check(len(actual)==1,'probe')
    row=actual[0]
    phones={}
    for event in lines(row/'trace.jsonl'):
        if event['role']!='fixture':continue
        data=event['data']
        if 'device' in data:device=data['device']
        if 'production' in data:
            check(data['production'] and data['ready'],'phone readiness')
            phones[device]=data
    check(set(phones)=={'U-A','V-A'},'phones')
    result[row.name]=phones
seen=set()
for raw in sys.argv[2:]:
    p=root/raw
    check(p.resolve().is_relative_to(root) and p.name.startswith('run'),'folder')
    check(read(p/'candidate.json')['frozen']==read(p.parent/'freeze.json'),'frozen')
    retired=read(p/'retired.json')
    check(set(retired['phones'])=={'U-A','V-A'} and retired['vm'],'retired')
    proof=read(p/('boundaries.json' if p.parent.name=='round1' else 'verified.json'))
    digest=hashlib.sha256((p/'trace.jsonl').read_bytes()).hexdigest()
    check(proof['real'] and proof['trace']==digest and digest not in seen,'trace')
    seen.add(digest)
    result[p.name]={'proof':digest,'receipts':proof.get('signed',proof.get('verified',proof.get('receipts'))),'end':retired['at']}
check(len(seen)==4,'four independent batches required')
with (root/'cross-check.json').open('x',encoding='utf8') as f:json.dump(result,f,indent=2)
print('verified',[(k,v['receipts']) for k,v in result.items() if k.startswith('run')])

