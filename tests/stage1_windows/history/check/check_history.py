"""Independent D5 verification of recovered content, device fanout and HA receipts."""
import hashlib
import json
from pathlib import Path
from collections import Counter
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'sync/check'))
from verify import ev, verify_transport, must, ROOTS, ALL, MATE, LINKS


def contents(r):
    return sorted((m['id'],m['peer'],m['direction'],m['text'],m.get('hash'),m.get('size'),m['read']) for m in r['rows'])


def verify(folder,library):
    def read(name):return ev.read(folder/(name+'.json'))
    c=read('candidate')
    frozen=c['frozen']
    real=bool(c['vm'])
    retired=read('retired')
    must(not c['probe'] and real==retired['vm']==read('devices')['real'],'retirement')
    must(frozen['files']['envelope_ffi.dll']==ev.sha(library),'native verifier')
    if real:
        must(set(retired['phones'])=={'U-A','V-A'} and read('vm-hashes')==frozen['files']
            and frozen==ev.read(folder.parent/'freeze.json'),'candidate')
    trace=[ev.loads(line) for line in (folder/'trace.jsonl').read_text(encoding='utf8').splitlines()]
    must(all('error' not in e['data'] and e['data'].get('exit',0)==0 for e in trace),'workers')
    if real:must(any(e['role']=='preflight' and e['data'].get('vm_tcp') for e in trace),'VM')
    plan=read('plan')
    must(set(plan)==ALL,'sources')
    calls=[]
    pending=None
    for e in trace:
        data=e['data']
        if e['role']=='command':
            must(pending is None,'unanswered')
            pending=data
        if 'reply' in data:
            must(pending and pending['actor']==e['role'] and 'denied' not in data['reply'],'actor')
            calls.append((e['case'],e['role'],pending,data['reply']))
            pending=None
    must(pending is None,'outstanding')
    def replies(d,phase,op=None):
        return [r for p,k,q,r in calls if p==phase and d==k and (op is None or q['op']==op)]
    before={d:replies(d,'archive','archive')[0] for d in ALL}
    after={d:replies(d,'restored')[-1] for d in ALL}
    old={before[d]['key'] for d in ROOTS}
    must(len(old)==2 and len({r['key'] for r in after.values()}|old)==6,'new key')
    targets={}
    exchanges=[]
    for e in trace:
        if e['role']!='exchange':continue
        t=e['data']
        devices=after if e['case']=='restored' else before
        d=t['actor']
        n=t.get('parts',1)
        expected=[devices[k]['key'] for k in ALL-{d}]
        must(t['source']==devices[d]['key'] and set(t['keys'])==set(expected) and
             len(t['ids'])==3*n and not set(t['ids'])&set(targets),'fanout')
        targets.update(dict.fromkeys(t['ids'],t['source']))
        exchanges.append((t['ids'],Counter(expected*n)))
    must(len(exchanges)==8 and len(targets)==30,'turns')
    states=list(after.values())+[before[d] for d in ROOTS]
    replicas,audit,sent=verify_transport(folder,library,read,states,targets,exchanges,after,old)
    for r in states:
        must(set(r['received'])=={i for i,v in sent.items() if v==r['key']},'inbox binding')
    def sample(seed,size):
        return hashlib.sha256(bytes((73*i+ord(seed[i%32]))&255 for i in range(size))).hexdigest()
    hashes={d:sample(v['seed'],v['size']) for d,v in plan.items()}
    archives={d:r['wire_hash'] for d,r in before.items()}
    must(len(set(archives.values()))==4,'distinct backups')
    must(not any(e['case']=='offline' and 'http' in e['data'] for e in trace),'offline transport')
    for d,r in before.items():
        original=contents(r)
        other=next(k for k in ALL if k[0]!=d[0])
        must(len(original)==len({m[0] for m in original})==10 and all(m[1]==before[other]['account'] for m in original),'history')
        must(original==contents(replies(d,'offline','rows')[-1]),'cold reopen')
        must(before[MATE[d]]['account']==r['account']==after[d]['account'] and r['version']==2 and after[d]['version']==4,'owners')
        must(len(r['contacts'])==1 and r['contacts']==after[d]['contacts'],'contacts')
        for actor,v in plan.items():
            own=actor[0]==d[0]
            valid=[m for m in original if m[4]==hashes[actor] and m[5]==v['size'] and m[2]==('outgoing' if own else 'incoming')]
            must(len(valid)==1 and valid[0][0].startswith(before[actor]['account']+':'),'attachment')
            if not own:
                must(len([m for m in original if m[4]==sample(v['seal'],8192) and m[5]==8192])==1,'seal hash')
                must(len([m for m in original if m[3]==v['text']])==1,'seal text')
        must(len(contents(after[d]))==12 and len({x[0] for x in contents(after[d])})==12,'restart send')
        source=before[MATE[d]] if d in ROOTS else r
        cold=replies(d,'restored','rows')[0]
        must(contents(cold)==contents(source) and cold['proofs']==source['proofs'],'restore history')
        must(set(contents(source))<=set(contents(after[d])) and after[d]['proofs']==source['proofs']+2,'retention')
        if d in ROOTS:
            accepted=[q for p,k,q,_ in calls if k==d and p=='recover' and q['op']=='restore']
            refused=[q for p,k,q,_ in calls if k==d and p=='archive' and q['op']=='restore']
            own=archives[MATE[d]]
            must(len(accepted)==2 and all(q['wire_hash']==own and not q.get('wrong') for q in accepted),'companion backup')
            must(len(refused)==3 and refused[0]['wire_hash'] in {archives[k] for k in ALL if k[0]!=d[0]}
                 and refused[1]['wire_hash']==own and refused[1].get('wrong') is True
                 and refused[2]['wire_hash'] not in archives.values(),'wrong owner, phrase and tamper')
            must(replies(d,'recover','root')[0]['messages']==[],'clean state')
            restored=replies(d,'recover','restore')
            must(len(restored)==2 and all(x['outcome']=='ok' and contents(x)==contents(source) for x in restored),'idempotent')
            bad=replies(d,'archive','restore')
            must(len(bad)==3 and all(x['outcome']=='rejected' and contents(x)==original for x in bad),'negative restore')
        for marker in [t['texts'][0] for t in (e['data'] for e in trace if e['role']=='exchange' and e['case']=='restored')]:
            must(sum(m[3]==marker for m in contents(after[d]))==1,'new message')
    seals={r['wire_hash']:d for _,d,q,r in calls if q['op'] in ['seal','sealtext']}
    must(len(seals)==8,'sealed objects')
    attempts=[(d,q['wire_hash'],r['outcome']) for _,d,q,r in calls if q['op']=='open']
    must(len(attempts)==48 and all(w in seals or result=='rejected' for _,w,result in attempts),'tamper')
    must(len({w for _,w,_ in attempts if w not in seals})==8,'tampered packages')
    for wire,d in seals.items():
        for k in ALL-{d}:
            must([result for t,w,result in attempts if w==wire and t==k]==
                 (['rejected'] if k==MATE[d] else ['ok','rejected']),'offline audience')
    return dict(real=real,online_files=4,source_sha256=hashes,device_files=12,seals=8,opened=16,refused=32,
        archive_exports=4,recoveries=2,negative_restores=6,restored_rows_per_device=10,post_restore_texts=2,
        statuses=dict(Counter(e['data']['status'] for e in trace if 'http' in e['data'])),
        signed=len(sent),replicas=replicas,head=audit['head'],trace=ev.sha(folder/'trace.jsonl'),end=retired['at'],formal_case_passed=False)


if __name__=='__main__':
    folder,library=map(Path,sys.argv[1:])
    proof=verify(folder,library)
    ev.write_new(folder/'verified.json',proof)
    print(json.dumps(proof))

