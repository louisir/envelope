"""Read only isolated runs. Summarize application outcomes without copying payloads."""
import base64,hashlib,json,sys
from collections import Counter
from pathlib import Path

def need(ok,label):
    if not ok:raise ValueError(label)

def review(root):
    root=root.resolve(strict=True)
    need(root.is_relative_to(Path(__file__).resolve().parents[4]/'artifacts/acceptance'),'run')
    load=lambda k: json.loads((root/k).read_text('utf8'))
    meta=load('candidate.json')
    retired=load('retired.json')
    real=bool(meta['vm'])
    need(real==retired['vm'] and not meta['probe'],'retirement')
    if real:
        need(set(retired['phones'])=={'U-A','V-A'} and meta['frozen']==json.loads((root.parent/'freeze.json').read_text('utf8')),'candidate')
    trace=(root/'trace.jsonl').read_bytes()
    events=[json.loads(line) for line in trace.splitlines()]
    rows=lambda kind:[e['data'] for e in events if e['role']==kind]
    audit=load('audit.json')
    ids=audit['ids']+audit.get('direct_ids',[])
    need(audit['verified'] and len(ids)==len(set(ids))==audit['result_guards_verified']==23+2*real,'receipts')
    devices={'U-A','V-A','U-W','V-W'}
    invalid=rows('invalid')
    expected=Counter((d,k) for d in devices for k in ('recipient','body','cut','header'))
    need(Counter((x['device'],x['kind']) for x in invalid)==expected and all(x['error'] and len(x['sha'])==64 for x in invalid),'invalid evidence')
    need(len(rows('resources'))==4 and {x['device'] for x in rows('resources')}==devices,'endpoints')
    stats={}
    hashes={}
    for rec in rows('resources'):
        samples=rec['samples']
        need(Counter(x['kind'] for x in samples)==dict.fromkeys(['contact','json','group','base64','short'],3),'samples')
        for s in samples:
            need(hashes.setdefault(s['kind'],s['sha'])==s['sha'] and s['delta']==0 and s['error'] and 0<=s['ms']<15000 and s['peak']>=s['rss']>0,'resource outcome')
        stats[rec['device']]=dict(max_ms=max(s['ms'] for s in samples),peak=max(s['peak'] for s in samples),
            rss=[x['rss'] for x in samples],errors=dict(Counter(s['error'] for s in samples)),files_delta=0)
    repeat=rows('repeat')
    need(len(repeat)==4*real,'repeat')
    if real:
        direct=[v for v in rows('wire') if v['via']=='direct' and v['result']=='ack_lost']
        need(len(direct)==2,'direct receipts')
        wire_hashes={base64.urlsafe_b64decode(v['hash']+'===').hex() for v in direct}
        need(len(wire_hashes)==2 and wire_hashes=={x['wire'] for x in repeat},'identical bytes')
        after=[e['data']['after'] for e in events if e['case']=='ackloss' and 'sync' in e['data'] and 'after' in e['data']]
        need(len(after)==2 and all(x['count']==1 and x['outcome']=='Delivered' and x['ackId']==x['id'] for x in after)
             and {x['id'] for x in after}=={x['id'] for x in repeat},'mailbox evidence')
        for d in ('U-W','V-A'):
            pair=[x for x in repeat if x['device']==d]
            need([x['cycle'] for x in pair]==[0,1] and pair[0]['id'] in ids and
                len({(x['id'],x['wire'],x['read']) for x in pair})==1,'duplicate')
    need(all(x['outcome'] in ('handled','duplicate','counter') for x in repeat),'offline handling')
    diag=rows('export')
    need(len(diag)==4 and {x['device'] for x in diag}==devices and all(not x['hits'] and x['records']>=1 for x in diag),'diagnostic')
    markers=set()
    def marker(b):
        need(len(b)>=32,'marker')
        markers.update([b,base64.b64encode(b),base64.urlsafe_b64encode(b)])
    for x in rows('command'):
        if x['op']=='text':marker(x['text'].encode())
        if x['op']=='diag':
            for s in x['markers']:
                if s.startswith('D1-'):marker(s.encode())
        if x['op']=='send5':
            seed=x['seed']
            marker(bytes((i*73+ord(seed[i%32]))&255 for i in range(48)))
    need(len(markers)>=10,'coverage')
    files=[p for p in (root/'private').rglob('*') if p.is_file()]+[root/'relay.log']
    need(sum(p.suffix=='.sqlite3' for p in files)==2 and sum(p.suffix=='.wal' for p in files)==3,'server copies')
    scanned=0
    for p in files:
        need(p.resolve().is_relative_to(root),'outside')
        tail=b''
        with p.open('rb') as f:
            while data:=f.read(1024**2):
                scanned+=len(data)
                block=tail+data
                if block.count(0)!=len(block):need(not any(m in block for m in markers),'unexpected marker')
                tail=block[-128:]
    outbound={}
    if real and any(k.endswith('/privacy.py') or k.endswith('\\privacy.py') for k in meta['frozen']['source']):
        scopes={}
        for event in events:
            data=event['data']
            if data.get('outbound') is not True:continue
            need(event['role'] in devices and data['id'] in ids and not data['hits']
                 and len(data['hash'])==64 and data['size']>0,'application buffer')
            need(scopes.setdefault(data['id'],data['hash'])==data['hash'],'changed ciphertext')
            outbound[event['role']]=outbound.get(event['role'],0)+1
        need(set(outbound)==devices and len(scopes)>=13,'application marker coverage')
        for item in repeat:need(scopes[item['id']]==item['wire'],'cipher mismatch')
    result=dict(real=real,trace=hashlib.sha256(trace).hexdigest(),receipts=len(ids),samples=hashes,limits=stats,
                imports=invalid,repeats=repeat,diagnostic=diag,server=dict(files=len(files),bytes=scanned,variants=len(markers),hits=False))
    if outbound:result['application']=dict(requests=outbound,unique=len(scopes),hits=False)
    return result

if __name__=='__main__':
    root=Path(sys.argv[1])
    result=review(root)
    with (root/'boundaries.json').open('x',encoding='utf8') as dest:json.dump(result,dest,indent=2)
    print('verified',result['real'],result['receipts'],result['server'])

