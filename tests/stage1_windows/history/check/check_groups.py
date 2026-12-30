"""Validate audience, raw attachment hashes, restored groups, senders and both replicas."""
import sys
from collections import Counter
from pathlib import Path
import hashlib,json
from check_history import ev,must,verify_transport,ROOTS,MATE,contents

SLOTS={'U-A','V-A','U-W','V-W'}
ALL=SLOTS|{'C-W','D-W'}
OWNERS=set(ROOTS)|{'C-W','D-W'}


def inventory(r):
    return sorted((m['conversation'],m['id'],m['peer'],m['direction'],m['text'],m.get('hash'),m.get('size'),m['read']) for m in r['rows'])


def file_hash(seed):
    return hashlib.sha256(bytes((73*i+ord(seed[i%32]))&255 for i in range(8192))).hexdigest()


def verify(folder,library):
    def read(name):return ev.read(folder/(name+'.json'))
    c=read('candidate')
    frozen=c['frozen']
    real=bool(c['vm'])
    retired=read('retired')
    must(not c['probe'] and real==retired['vm']==read('devices')['real'],'retirement')
    must(frozen['files']['envelope_ffi.dll']==ev.sha(library),'ffi')
    if real:
        must(set(retired['phones'])=={'U-A','V-A'} and read('vm-hashes')==frozen['files']
            and frozen==ev.read(folder.parent/'freeze.json'),'candidate')
    trace=[ev.loads(line) for line in (folder/'trace.jsonl').read_text(encoding='utf8').splitlines()]
    must(all('error' not in e['data'] and e['data'].get('exit',0)==0 for e in trace),'workers')
    if real:must(any(e['role']=='preflight' and e['data'].get('vm_tcp') for e in trace),'vm')
    calls=[]
    pending=None
    for e in trace:
        d=e['data']
        if e['role']=='command':
            must(pending is None,'pending command')
            pending=d
        if 'reply' in d:
            must(pending and pending['actor']==e['role'] and ('denied' in d['reply'])==pending['negative'],'command')
            calls.append((e['case'],e['role'],pending,d['reply']))
            pending=None
    must(pending is None,'missing reply')
    def select(phase,d,op):
        return [(q,r) for p,k,q,r in calls if p==phase and d==k and q['op']==op]
    before={d:select('archive',d,'archive')[0][1] for d in ALL}
    after={d:select('restored',d,'rows')[-1][1] for d in ALL}
    cold={d:select('restored',d,'rows')[0][1] for d in ALL}
    must(len({r['wire_hash'] for r in before.values()})==len(ALL),'distinct archives')
    old={before[d]['key'] for d in ROOTS}
    must(len(old)==2 and len(old|{r['key'] for r in after.values()})==8,'new device keys')
    must(len({before[d]['account'] for d in OWNERS})==4,'four accounts')
    for d in ALL:
        must(before[d]['account']==after[d]['account'] and before[d]['contacts']==after[d]['contacts'],'account and contacts')
        if d in SLOTS:must(after[d]['account']==after[MATE[d]]['account'] and after[d]['version']==4,'bindings')
        else:must(after[d]['version']==1,'extra account')
    groups=before['U-A']['groups']
    must(Counter((g['policy'],g['owner']) for g in groups.values())==
        Counter((p,before[d]['account']) for p in ('normal','verified','consensus') for d in ROOTS),'six groups')
    def metadata(r):
        return {gid:{k:v for k,v in g.items() if k!='trusted'} for gid,g in r['groups'].items()}
    for gid,g in groups.items():
        consensus=g['policy']=='consensus'
        must(g['active'] and g['epoch']==len(g['log'])==8+consensus,'epoch')
        must([a['kind'] for a in g['log']]==['create','accept','accept','rename','avatar','invite','accept']+
            (['endorse'] if consensus else [])+['remove'],'control log')
        must(g['members']=={before[k]['account']:'removed' if k=='D-W' else 'active' for k in OWNERS},'members')
    targets={}
    exchanges=[]
    per_policy=Counter()
    exchanges_raw=[e for e in trace if e['role']=='exchange']
    turns=[e['data'] for e in trace if e['role']=='group_turn']
    must(len(turns)==len(exchanges_raw)==68,'turn count')
    online=[]
    for t,e in zip(turns,exchanges_raw):
        group=groups[t['gid']]
        kind=t['kind']
        policy=group['policy']
        entry=e['data']
        d=t['actor']
        current=after if e['case']=='restored' else before
        should=set(ALL)
        if kind in ['file','text']:
            should.discard('D-W')
            if policy=='verified':should.discard('C-W')
            online.append(t)
        elif kind not in ['invite','remove','endorse'] and d!='D-W':should.discard('D-W')
        should.discard(d)
        keys=[current[k]['key'] for k in should]
        must(set(t['targets'])==should and entry['actor']==d and entry['source']==current[d]['key']
            and Counter(keys)==Counter(entry['keys']) and len(entry['ids'])==len(should)
            and not set(entry['ids'])&set(targets),'group audience')
        targets.update(dict.fromkeys(entry['ids'],entry['source']))
        exchanges.append((entry['ids'],Counter(keys)))
        per_policy[policy]+=len(keys)
    must(len(targets)==286 and per_policy=={'normal':94,'verified':88,'consensus':104},'delivery counts')
    states=list(after.values())+[before[d] for d in ROOTS]
    replicas,audit,sent=verify_transport(folder,library,read,states,targets,exchanges,after,old,roots=OWNERS)
    for r in states:must(set(r['received'])=={i for i,k in sent.items() if k==r['key']},'client inbox')
    rejected=[q for _,_,q,r in calls if 'denied' in r]
    must(len(rejected)==44,'unauthorized attempts')
    packages={r['wire_hash']:(d,q) for _,d,q,r in calls if q.get('kind') in ('sealtext','seal')}
    must(len(packages)==12 and not any(e['case']=='offline' and 'http' in e['data'] for e in trace),'offline')
    attempts=[(d,q['wire_hash'],r['outcome']) for _,d,q,r in calls if q['op']=='open']
    must(len(attempts)==84 and len({h for d,h,res in attempts if h not in packages and res=='rejected'})==12,'tampered')
    for h,(d,q) in packages.items():
        for k in ALL-{d,MATE[d]}:
            can_open=k!='D-W' and (k!='C-W' or groups[q['gid']]['policy']!='verified')
            expect=['ok','rejected'] if can_open and k in SLOTS else ['ok' if can_open else 'rejected']
            must([res for x,w,res in attempts if x==k and w==h]==expect,'offline audience')
    for d in ALL:
        source=before[MATE[d]] if d in ROOTS else before[d]
        must(metadata(before[d])==metadata(before['U-A'])==metadata(cold[d])==metadata(after[d]),'restored controls')
        must(inventory(before[d])==inventory(select('offline',d,'rows')[-1][1]),'archive reopen')
        must(inventory(cold[d])==inventory(source) and cold[d]['proofs']==source['proofs']
             and cold[d]['contacts']==source['contacts'],'cold restore')
        must(set(inventory(source))<=set(inventory(after[d])),'retention')
        if d in ROOTS:
            must(all(set(g['trusted'])<={after[d]['account']} for g in cold[d]['groups'].values()),'local trust')
            restores=select('recover',d,'restore')
            must(len(restores)==2 and all(q['wire_hash']==source['wire_hash'] and r['outcome']=='ok'
                and inventory(r)==inventory(source) and metadata(r)==metadata(source)
                and r['proofs']==source['proofs'] and r['contacts']==source['contacts'] for q,r in restores),'idempotent import')
            bad=select('archive',d,'restore')
            must(len(bad)==3 and bad[0][0]['wire_hash'] in {r['wire_hash'] for r in before.values() if r['account']!=source['account']}
                 and bad[1][0]['wire_hash']==source['wire_hash'] and bad[1][0]['wrong']
                 and bad[2][0]['wire_hash'] not in {r['wire_hash'] for r in before.values()}
                 and all(r['outcome']=='rejected' and inventory(r)==inventory(before[d]) and r['groups']==before[d]['groups']
                 and r['proofs']==before[d]['proofs'] and r['contacts']==before[d]['contacts'] for q,r in bad),'negative restore')
        expected=[]
        for t in online:
            if d in [t['actor'],*t['targets']]:expected.append((t['gid'],t['actor'],t['kind'],t['marker']))
        for h,(actor,q) in packages.items():
            if (d,h,'ok') in attempts:expected.append((q['gid'],actor,q['kind'],q['value']))
        rows=after[d]['rows']
        must(len(expected)==len(rows)==len({r['id'] for r in rows}),'unique row count '+d)
        for gid,actor,kind,seed in expected:
            owner=after[actor]['account']
            matches=[m for m in rows if (m.get('hash')==file_hash(seed) and m.get('size')==8192 if kind in ('file','seal') else m['text']==seed)
                and m['conversation']==gid and m['peer']==owner and m['id'].startswith(owner+':')
                and m['direction']==('outgoing' if owner==after[d]['account'] else 'incoming')]
            must(len(matches)==1,'message or attachment '+d)
    return dict(real=real,groups=6,turns=len(turns),rejected=len(rejected),by_policy=dict(per_policy),
        archives=len(before),restores=2,negative_restores=6,offline_objects=len(packages),
        opened=sum(r=='ok' for _,_,r in attempts),refused=sum(r=='rejected' for _,_,r in attempts),
        rows_before={k:len(r['rows']) for k,r in before.items()},rows_final={k:len(r['rows']) for k,r in after.items()},
        statuses=dict(Counter(e['data']['status'] for e in trace if 'http' in e['data'])),
        signed=len(sent),replicas=replicas,head=audit['head'],trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':
    folder,library=map(Path,sys.argv[1:])
    proof=verify(folder,library)
    ev.write_new(folder/'verified.json',proof)
    print(json.dumps(proof))

