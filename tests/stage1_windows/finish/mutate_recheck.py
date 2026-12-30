"""The logged seal bytes are intentionally replaced by their SHA-256 digest."""
from guarded_review import evidence, transport, report, must, Counter, ev, ALL
from guard_round import OTHER, PAIR
from hashlib import sha256


def verify(folder,lib):
    read,real,retired,trace,calls=evidence(folder,lib,'mutate')
    after={d:r for phase,d,q,r in calls if phase=='reopen' and q['op']=='rows'}
    must(set(after)==ALL,'restart')
    for d in ('U-A','V-A'):
        checks=[(q['variant'],r) for phase,t,q,r in calls if t==d and q['op']=='mutateSeal']
        must([v for v,r in checks]==['grow','rewrite','shrink'] and
             all(r['refused'] and r['unchanged'] and r['applied']==1 and r['residual']==0
                 for v,r in checks),'reject mutation without side effects')
        (q,sealed),=[(q,r) for phase,t,q,r in calls if t==d and q['op']=='seal']
        seed=q['seed']
        digest=sha256(bytes((73*i+ord(seed[i%32]))&255 for i in range(8193))).hexdigest()
        must(len(bytes.fromhex(sealed['wire_hash']))==32 and sealed['source']==digest,'source file')
        for target in (OTHER[d],PAIR[OTHER[d]]):
            results=[r['outcome'] for phase,t,item,r in calls if target==t and
                     item['op']=='open' and item['wire_hash']==sealed['wire_hash']]
            rows=after[target]['rows']
            expected=['ok','rejected']
            if target=='V-W':
                expected.insert(0,'rejected')
                cold,=[r for phase,t,item,r in calls if phase=='missing' and t==target and item['op']=='open']
                must(cold['reason']=='InvalidOperationException' and not cold['messages'],'missing directory')
            must(results==expected and len(rows)==len({x['id'] for x in rows})==7 and
                 sum(x.get('hash')==digest and x['size']==8193 for x in rows)==1,'exact file')
    replicas,audit,sent=transport(folder,lib,read,trace,after)
    codes=Counter(e['data']['status'] for e in trace if 'http' in e['data'])
    must(len(sent)==18 and max(codes)<500,'status')
    return dict(real=real,scenario='mutate',signed=len(sent),replicas=replicas,head=audit['head'],
        rejected=6,opened=4,replayed=4,statuses=dict(codes),trace=ev.sha(folder/'trace.jsonl'),
        end=retired['at'],formal_case_passed=False)


if __name__=='__main__':report(verify)
